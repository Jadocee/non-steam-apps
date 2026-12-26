import contextlib
import errno
import io
import os
import pty
import signal
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import _fakes
from nonsteamapps import fsutil, ui


class Wide(_fakes.Terminal):
    """A terminal of a given width."""

    def __init__(self, width):
        super().__init__()
        self.width = width


class ReasonTests(unittest.TestCase):
    def test_a_systems_error_is_told_in_words_also_where_urllib_wraps_it(self):
        offline = OSError(-3, "Temporary failure in name resolution")
        for exc, words in ((OSError(errno.ENOSPC, "No space left on device", "/home/deck/x"), "/home/deck/x: the disk is full"),
                           (urllib.error.URLError(offline), "temporary failure in name resolution"),
                           (urllib.error.URLError("unknown url type: x"), "<urlopen error unknown url type: x>"),
                           (urllib.error.HTTPError("https://example.org", 404, "Not Found", {}, None), "HTTP Error 404: Not Found"),
                           (ValueError("not a list"), "not a list")):
            self.assertEqual(ui.reason(exc), words)

    def test_of_two_files_the_one_that_could_not_be_written_is_named(self):
        for number, wanted in ((errno.EACCES, "permission denied"), (errno.ENOSPC, "the disk is full")):
            with self.subTest(wanted):
                failure = OSError(number, os.strerror(number), "/program/launcher", None, "/home/deck/link")
                self.assertEqual(ui.reason(failure), f"/home/deck/link: {wanted}")

    def test_a_file_that_cannot_be_replaced_is_named_and_not_the_one_beside_it(self):
        for step, named in (("tempfile.mkstemp", ("/home/deck/.settings.x1y2.tmp",)), ("os.fsync", ()),
                            ("os.replace", ("/home/deck/.x", None, "/home/deck/y"))):
            failure = PermissionError(errno.EACCES, "Permission denied", *named)
            with self.subTest(step), tempfile.TemporaryDirectory() as folder, \
                    mock.patch(f"nonsteamapps.fsutil.{step}", side_effect=failure):
                with self.assertRaises(PermissionError) as raised:
                    fsutil.atomic_write_bytes(Path(folder) / "settings", b"A=1")
                self.assertEqual((ui.reason(raised.exception), os.listdir(folder)), (f"{folder}/settings: permission denied", []))


class FitTests(unittest.TestCase):
    def fit(self, message, width=60, taken=4):
        with mock.patch.dict(os.environ, {"TERM": "xterm"}), mock.patch("nonsteamapps.ui.columns", side_effect=lambda stream: stream.width):
            return ui.fit(message, Wide(width), taken)

    def test_lines_break_between_words_and_go_on_beneath_the_first(self):
        found = self.fit("Steam was left running, so its library stays as it was for now and until Steam may close.")
        self.assertEqual(found, ["Steam was left running, so its library stays as it was", "    for now and until Steam may close."])

    def test_a_command_stays_whole(self):
        found = self.fit("Once Steam may close, run: ~/.local/bin/nonsteamapps steam add youtube --user 111. Then wait for it.")
        self.assertEqual(found, ["Once Steam may close, run:", "    ~/.local/bin/nonsteamapps steam add youtube --user 111.", "    Then wait for it."])

    def test_a_width_that_is_unknown_or_absurd(self):
        self.assertEqual(len(self.fit("word " * 40, 0)), 3)
        self.assertTrue(all(len(line) < 40 for line in self.fit("word " * 40, 12)))
        self.assertTrue(all(len(line) < 100 for line in self.fit("word " * 100, 300)))

    def test_what_goes_elsewhere_and_commands_to_copy_stay_as_they_are(self):
        long = "word " * 40
        self.assertEqual(ui.fit(long, io.StringIO()), [long])
        self.assertEqual(self.fit("  sudo rm " + long), ["  sudo rm " + long])


class PutOffTests(unittest.TestCase):
    def test_ctrl_c_has_its_usual_effect_once_the_block_has_ended(self):
        self.addCleanup(signal.signal, signal.SIGINT, signal.getsignal(signal.SIGINT))
        ended = []
        stops = self.assertRaises(KeyboardInterrupt)
        for usual, effect in ((signal.default_int_handler, stops), (signal.SIG_IGN, contextlib.nullcontext())):
            signal.signal(signal.SIGINT, usual)
            with self.subTest(usual), effect, ui.put_off(signal.SIGINT):
                signal.raise_signal(signal.SIGINT)
                ended.append(usual)
        self.assertEqual(ended, [signal.default_int_handler, signal.SIG_IGN])


class ConfirmTests(unittest.TestCase):
    def ask(self, *typed, default=False, before=""):
        """Ask on a terminal that sends ``before`` at once, and each of ``typed`` once a question stands there; return the answer and the screen."""
        master, slave = pty.openpty()
        name, screen = os.ttyname(slave), []
        real = open

        def terminal(path, *args, **kwargs):
            return real(name if path == "/dev/tty" else path, *args, **kwargs)

        def type_answers():
            for answer in typed:
                seen = len(screen)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not "".join(screen[seen:]).endswith("] "):
                    screen.append(os.read(master, 4096).decode(errors="replace"))
                time.sleep(0.05)
                os.write(master, answer.encode(errors="surrogateescape"))

        os.write(master, before.encode())
        time.sleep(0.05)
        typist = threading.Thread(target=type_answers, daemon=True)
        with mock.patch("builtins.open", terminal), mock.patch.object(ui, "_COLOUR", False), mock.patch.object(ui, "assume_yes", False):
            typist.start()
            answer = ui.confirm("Close Steam now?", default=default)
            typist.join()
        os.close(slave)
        os.close(master)
        return answer, "".join(screen)

    def test_what_was_typed_before_the_question_is_not_its_answer(self):
        self.assertIs(self.ask("y\n", default=False, before="n\n\n")[0], True)

    def test_an_unclear_answer_is_asked_about_again(self):
        answer, screen = self.ask("yep\n", "\n", default=True)
        self.assertIs(answer, True)
        self.assertIn("Please answer y for yes or n for no. [Y/n] ", screen)

    def test_a_byte_that_is_no_text_is_an_unclear_answer(self):
        self.assertIs(self.ask("\udcff\n", "y\n")[0], True)

    def test_an_end_of_input_is_a_no(self):
        self.assertIs(self.ask("\x04", default=True)[0], False)


if __name__ == "__main__":
    unittest.main()
