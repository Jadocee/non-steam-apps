import base64
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

import _paths
from nonsteamapps import artwork
from test_artwork import chromium

THEME = Path(_paths.ROOT) / "src" / "share" / "userstyles" / "nonsteamapps-steamos.css"
YOUTUBE = """
.AF89N, .fLo1Nd { background-color: #f1f1f1; }
.LXFmc .AF89N, .LXFmc .fLo1Nd { background-color: #f03; }
.fLo1Nd { height: 100%; }
.QBQn5 { background-color: #606060; }
.PQKKSe { position: relative; }
body { margin: 0; background: #000; }
[idomkey="progress-bar"] { display: flex; height: 10px; margin-bottom: 10px; }
[idomkey^="chapter-"] { height: 10px; }
.dySudf { background-color: #606060; height: 10px; overflow: hidden; position: relative; width: 400px; margin-bottom: 10px; }
.tkZjRe, .STXq3b { height: 100%; left: 0; position: absolute; }
.tkZjRe { background-color: #373737; }
.STXq3b { background-color: #f1f1f1; }
.SiJJYc .STXq3b { background: linear-gradient(to right, #f03 80%, #ff2791 100%); }
.V1P8sb .tkZjRe { background-color: #e1002d; }
ytlr-thumbnail-overlay-resume-playback-renderer, yt-thumbnail-overlay-progress-bar-view-model { display: block; width: 200px; margin-bottom: 10px; }
.mSnwOd, .qR1Zrb { background-color: #606060; height: 10px; }
.Y7ta6, .wTHb2c { background: linear-gradient(to right, #f03 80%, #ff2791 100%); height: 10px; margin-top: -10px; }
.DC68Tc, .Yk9sQc { display: block; height: 100px; position: relative; width: 200px; }
.DC68Tc::after, .Yk9sQc::after { border: 10px solid #fff; box-sizing: border-box; content: ""; display: none; inset: 0; position: absolute; }
.HTybHf.gQJ8Cf.i8jpX.qO1Imc.MWlxfd.HTybHf .DC68Tc::after, .vWm97c.SJru8e.ptgq2d::after { border-color: #f1f1f1 !important; display: block; }
.EZJGFd, .r9zwG { display: block; height: 20px; width: 200px; }
.WqNcAe.BZ345e, .MIiKQd.lu66D { background-color: #f1f1f1; color: #0f0f0f; }
.uZGnv { background-color: currentcolor; display: block; height: 20px; width: 100px; }
"""
SPONSORBLOCK = """
ytlr-multi-markers-player-bar-renderer [idomkey^="chapter-"]::after {
    content: ''; position: absolute; inset: 0; pointer-events: none; opacity: 0.7;
}
ytlr-multi-markers-player-bar-renderer [idomkey="chapter-0"]::after {
    background: linear-gradient(to right, transparent 50%, #00d400 50%, #00d400 100%, transparent 100%);
}
"""


def chapters(current: int, count: int = 4, inline: bool = False, named: bool = True) -> str:
    """A chapter bar as YouTube's TV interface draws it: chapters before the current one played, coloured by a class or inline,
    and the current one holding the playhead's part, named ``current-chapter`` unless ``named`` is false."""
    parts = []
    for index in range(count):
        if index < current:
            colour = "background: rgb(255, 0, 51); " if inline else ""
            parts.append(f'<div idomkey="chapter-{index}" class="PQKKSe I0ojfb AF89N" style="{colour}width: 100px"></div>')
        elif index == current:
            name = ' idomkey="current-chapter"' if named else ""
            parts.append(f'<div idomkey="chapter-{index}" class="PQKKSe I0ojfb QBQn5 qH4xQd" style="width: 100px">'
                         f'<div class="fLo1Nd"{name} style="width: 40%"></div></div>')
        else:
            parts.append(f'<div idomkey="chapter-{index}" class="PQKKSe I0ojfb QBQn5 qH4xQd" style="width: 100px"></div>')
    parts.append('<div class="PQKKSe" idomkey="segment" style="position: absolute; left: 0"></div>')
    return '<div idomkey="progress-bar" class="afTAdb v25Ekb">' + "".join(parts) + "</div>"


def pixel(png: bytes) -> tuple:
    """The colour of a one-pixel PNG, whose row is the same whatever filter it was written with."""
    position, data, channels = 8, b"", 3
    while position < len(png):
        length, kind = struct.unpack(">I4s", png[position:position + 8])
        body = png[position + 8:position + 8 + length]
        if kind == b"IHDR":
            channels = {2: 3, 6: 4}[body[9]]
        elif kind == b"IDAT":
            data += body
        position += 12 + length
    row = zlib.decompress(data)
    return tuple(row[1:1 + channels])[:3]


class SteamOsThemeTests(unittest.TestCase):
    """NonSteamApps' SteamOS theme on the player bar of YouTube's TV interface, in a real Chromium; skipped where none starts."""

    def setUp(self):
        program = chromium()
        if program is None:
            self.skipTest("no Chromium on this machine")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.browser = artwork.Browser(program, timeout=30)
        try:
            self.browser.start()
        except artwork.BrowserError as exc:
            self.skipTest(f"Chromium did not start here: {exc}")
        self.addCleanup(self.browser.close)
        self.session = self.browser.page()

    def draw(self, body: str, styles: str = "") -> None:
        """Load ``body`` with YouTube's styles, VacuumTube's ``styles`` and the theme, in that order."""
        page = Path(self.tmp.name) / "player.html"
        page.write_text(f"<!doctype html><style>{YOUTUBE}</style><style>{styles}</style><style>{THEME.read_text()}</style>{body}")
        self.assertTrue(self.browser.load(self.session, page.as_uri(), 600, 200, transparent=False))

    def show(self, bars: str, seeking: bool = False, styles: str = "") -> None:
        """Draw ``bars`` in YouTube's player bar, in its style while seeking if ``seeking``, with VacuumTube's ``styles``."""
        focused = ' class="LXFmc"' if seeking else ""
        self.draw(f"<ytlr-progress-bar><ytlr-multi-markers-player-bar-renderer idomkey=\"player-bar-renderer\"{focused}>{bars}"
                  "</ytlr-multi-markers-player-bar-renderer></ytlr-progress-bar>", styles)

    def colour(self, x: int, y: int) -> tuple:
        shot = self.browser.call("Page.captureScreenshot", {"format": "png", "clip": {"x": x, "y": y, "width": 1, "height": 1, "scale": 1}},
                                 self.session)["data"]
        return pixel(base64.b64decode(shot))

    def assertBlue(self, colour: tuple) -> None:
        red, green, blue = colour
        self.assertTrue(red < 60 and 130 < green < 190 and blue > 230, colour)

    def test_chapters_already_played_turn_blue_however_youtube_colours_them_and_those_to_come_stay_grey(self):
        self.show(chapters(2) + chapters(2, inline=True) + chapters(0))
        for row in (5, 25):
            self.assertBlue(self.colour(50, row))
            self.assertBlue(self.colour(150, row))
            self.assertBlue(self.colour(220, row))
            self.assertEqual(self.colour(280, row), (96, 96, 96))
            self.assertEqual(self.colour(350, row), (96, 96, 96))
        self.assertBlue(self.colour(20, 45))
        self.assertEqual(self.colour(80, 45), (96, 96, 96))
        self.assertEqual(self.colour(150, 45), (96, 96, 96))

    def test_chapters_already_played_stay_blue_while_seeking_where_youtube_turns_them_red(self):
        self.show(chapters(2) + chapters(2, inline=True), seeking=True)
        for row in (5, 25):
            self.assertBlue(self.colour(50, row))
            self.assertBlue(self.colour(150, row))
            self.assertBlue(self.colour(220, row))
            self.assertEqual(self.colour(280, row), (96, 96, 96))
            self.assertEqual(self.colour(350, row), (96, 96, 96))

    def test_chapters_already_played_turn_blue_whatever_youtube_names_the_playheads_part(self):
        for seeking in (False, True):
            with self.subTest(seeking=seeking):
                self.show(chapters(2, named=False), seeking=seeking)
                self.assertBlue(self.colour(50, 5))
                self.assertBlue(self.colour(150, 5))
                self.assertBlue(self.colour(220, 5))
                self.assertEqual(self.colour(280, 5), (96, 96, 96))
                self.assertEqual(self.colour(350, 5), (96, 96, 96))

    def test_sponsorblock_segments_keep_their_colour_on_chapters_already_played(self):
        self.show(chapters(2), styles=SPONSORBLOCK)
        self.assertBlue(self.colour(20, 5))
        red, green, blue = self.colour(70, 5)
        self.assertTrue(green > 180 and blue < 120, (red, green, blue))

    def assertGrey(self, colour: tuple) -> None:
        self.assertTrue(max(colour) - min(colour) <= 2 and max(colour) < 80, colour)

    def test_the_slider_is_blue_to_the_playhead_and_grey_where_the_video_has_only_loaded(self):
        slider = ('<div dir="ltr" aria-hidden="true" class="dySudf MheVmd" idomkey="slider">'
                  '<div class="tkZjRe" style="width: 300px"></div><div class="STXq3b" style="width: 100px"></div></div>')
        for mode in ("", "SiJJYc", "V1P8sb"):
            with self.subTest(mode=mode or "playing"):
                self.draw(f'<ytlr-progress-bar class="{mode}">{slider}</ytlr-progress-bar>')
                self.assertBlue(self.colour(50, 5))
                self.assertGrey(self.colour(200, 5))
                self.assertEqual(self.colour(350, 5), (96, 96, 96))

    def test_the_bars_on_videos_already_started_are_blue_in_both_kinds_of_tile(self):
        self.draw('<ytlr-thumbnail-overlay-resume-playback-renderer dir="ltr"><div idomkey="background" class="mSnwOd"></div>'
                  '<div idomkey="progress" class="Y7ta6" style="width: 50%"></div></ytlr-thumbnail-overlay-resume-playback-renderer>'
                  '<yt-thumbnail-overlay-progress-bar-view-model dir="ltr"><div idomkey="qR1Zrb" class="qR1Zrb"></div>'
                  '<div idomkey="wTHb2c" class="wTHb2c" style="width: 50%"></div></yt-thumbnail-overlay-progress-bar-view-model>')
        for row in (5, 25):
            self.assertBlue(self.colour(50, row))
            self.assertEqual(self.colour(150, row), (96, 96, 96))

    def test_a_highlighted_tiles_ring_is_game_modes_in_either_element_over_youtubes_own_important_colour(self):
        self.draw('<ytlr-tile-renderer class="OAZaid HTybHf gQJ8Cf i8jpX qO1Imc MWlxfd zylon-focus">'
                  '<ytlr-tile-header-renderer class="yDUxac DC68Tc"></ytlr-tile-header-renderer></ytlr-tile-renderer>'
                  '<yt-lockup-view-model class="CVnxtb hPAIw zylon-focus"><thumbnail class="Yk9sQc vWm97c ptgq2d SJru8e"></thumbnail></yt-lockup-view-model>')
        for row in (50, 150):
            self.assertEqual(self.colour(5, row), (220, 222, 223))

    def test_a_highlighted_button_is_game_modes_grey_with_white_text_in_either_element(self):
        self.draw('<ytlr-button class="EZJGFd BZ345e WqNcAe zylon-focus"><span class="uZGnv"></span></ytlr-button>'
                  '<yt-button-container class="r9zwG lu66D MIiKQd zylon-focus"><span class="uZGnv"></span></yt-button-container>')
        for row in (10, 30):
            self.assertEqual((self.colour(50, row), self.colour(150, row)), ((255, 255, 255), (61, 68, 80)))

    def test_a_bar_without_chapters_colours_its_played_part(self):
        self.show('<div idomkey="progress-bar" class="afTAdb v25Ekb"><div style="width: 100%; height: 10px">'
                  '<div class="fLo1Nd STXq3b" idomkey="current-chapter" style="width: 50%"></div></div></div>')
        self.assertBlue(self.colour(100, 5))


if __name__ == "__main__":
    unittest.main()
