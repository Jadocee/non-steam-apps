import os
import subprocess
import unittest
from unittest import mock

import _paths
from nonsteamapps import notice


class NoticeTests(unittest.TestCase):
    def shown(self, height=1080, found="/usr/bin/zenity", environ={"DISPLAY": ":1"}, **run):
        with mock.patch("shutil.which", return_value=found), mock.patch.dict(os.environ, environ, clear=True), \
                mock.patch("nonsteamapps.display.screen_height", return_value=height), mock.patch("subprocess.run", **run) as called:
            notice.show("YouTube cannot start", "VacuumTube is <gone>.", "To install it again, run:")
        return called

    def test_the_paragraphs_are_shown_until_a_minute_is_over(self):
        call = self.shown().call_args
        self.assertEqual(call.args[0], [
            "/usr/bin/zenity", "--error", "--no-markup", "--width=560", "--timeout=60", "--ok-label=Close", "--title=YouTube cannot start",
            "--text=VacuumTube is <gone>.\n\nTo install it again, run:\n\nThis message closes by itself after a minute."])
        self.assertEqual(call.kwargs["env"]["GDK_SCALE"], "2")

    def test_a_handhelds_screen_keeps_the_size_it_has(self):
        self.assertIsNone(self.shown(height=800).call_args.kwargs["env"])

    def test_nothing_is_shown_without_a_screen_or_zenity(self):
        self.shown(environ={}).assert_not_called()
        self.shown(found=None).assert_not_called()

    def test_a_window_that_fails_does_no_harm(self):
        self.shown(side_effect=subprocess.TimeoutExpired("zenity", 70))
        self.shown(side_effect=OSError("no"))


if __name__ == "__main__":
    unittest.main()
