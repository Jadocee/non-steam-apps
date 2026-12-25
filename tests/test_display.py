import os
import unittest
from types import SimpleNamespace
from unittest import mock

import _paths  # noqa: F401
from nonsteamapps import display


class ScaleTests(unittest.TestCase):
    def test_auto_scale_shows_a_720p_layout_on_a_tv_in_game_mode(self):
        self.assertEqual([display.scale("auto", True, h) for h in (800, 1080, 1200, 1440, 2160)], [None, 1.5, 1.75, 2.0, 3.0])
        self.assertIsNone(display.scale("auto", False, 2160))
        self.assertEqual(display.scale("1.25", False), 1.25)
        self.assertEqual(display.scale("9", True), 4.0)
        self.assertIsNone(display.scale("1", True))
        self.assertIsNone(display.scale("big", True))

    def test_a_handhelds_own_screen_gets_the_handheld_scale_and_a_tv_its_own(self):
        self.assertEqual([display.scale("auto", True, h, handheld=True) for h in (800, 1080, 2160)], [1.25, 1.5, 3.0])
        self.assertIsNone(display.scale("auto", False, 800, handheld=True))
        self.assertEqual(display.scale("1.5", True, 800, handheld=True), 1.5)
        self.assertIsNone(display.scale("1", True, 800, handheld=True))
        with mock.patch("nonsteamapps.display.screen_height", return_value=None):
            self.assertIsNone(display.scale("auto", True, handheld=True))

    def test_a_tvs_size_starts_at_1000_pixels_tall(self):
        self.assertEqual([display.tv_sized(height) for height in (None, 0, 800, 999, 1000, 2160)], [False, False, False, False, True, True])

    def test_auto_scale_can_fit_a_1080p_layout_instead(self):
        self.assertEqual([display.scale("auto", True, h, layout=1080) for h in (1080, 1200, 1440, 2160)], [None, None, 1.25, 2.0])
        self.assertEqual(display.scale("1.5", True, 2160, layout=1080), 1.5)

    def test_the_screen_height_comes_from_xrandr(self):
        output = "Screen 0: minimum 16 x 16, current 3840 x 2160, maximum 32767 x 32767\n"
        self.addCleanup(display.screen_size.cache_clear)
        display.screen_size.cache_clear()
        with mock.patch.dict(os.environ, {"DISPLAY": ":0"}), \
                mock.patch("nonsteamapps.display.subprocess.run", return_value=SimpleNamespace(stdout=output)) as xrandr:
            self.assertEqual(display.screen_height(), 2160)
            self.assertEqual(display.screen_size(), (3840, 2160))
            self.assertEqual([display.window_size(factor) for factor in (None, 1.5, 3.0)], [(3840, 2160), (2560, 1440), (1280, 720)])
            xrandr.assert_called_once()
        for environment, failure in (({}, None), ({"DISPLAY": ":0"}, FileNotFoundError())):
            display.screen_size.cache_clear()
            with self.subTest(environment), mock.patch.dict(os.environ, environment, clear=True), \
                    mock.patch("nonsteamapps.display.subprocess.run", side_effect=failure):
                self.assertIsNone(display.window_size(1.5))
                self.assertIsNone(display.screen_height())


if __name__ == "__main__":
    unittest.main()
