import json
import tempfile
import unittest
from pathlib import Path

import _paths
from nonsteamapps import hdmiaudio, jellyfin


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.conf = self.folder / jellyfin.SETTINGS

    def sections(self):
        return json.loads(self.conf.read_text())["sections"]

    def test_a_new_profile_starts_at_jellyfins_version_with_the_tv_values(self):
        changed = jellyfin.apply(self.folder, jellyfin.TV)
        self.assertEqual(len(changed), len(jellyfin.TV))
        data = json.loads(self.conf.read_text())
        self.assertEqual(data["version"], 7)
        self.assertEqual(data["sections"]["video"], {"cache": 500, "allow_transcode_to_hevc": True, "prefer_transcode_to_h265": True,
                                                     "hardwareDecoding": "enabled"})
        self.assertEqual(data["sections"]["subtitles"], {"size": 42, "border_size": 4})
        self.assertEqual(jellyfin.apply(self.folder, jellyfin.TV), [])

    def test_jellyfins_defaults_and_its_own_values_are_replaced_and_a_choice_stays_until_an_install(self):
        self.conf.write_text(json.dumps({"version": 8, "sections": {"main": {"fullscreen": True},
                                                                    "subtitles": {"size": -1, "border_size": 2},
                                                                    "video": {"cache": 75, "hardwareDecoding": "copy"}}}))
        changed = jellyfin.apply(self.folder, jellyfin.TV)
        self.assertNotIn("subtitles.border_size", changed)
        self.assertIn("subtitles.size", changed)
        data = json.loads(self.conf.read_text())
        self.assertEqual((data["version"], data["sections"]["main"]), (8, {"fullscreen": True}))
        self.assertEqual(data["sections"]["subtitles"], {"size": 42, "border_size": 2})
        data["sections"]["video"]["cache"] = 150
        self.conf.write_text(json.dumps(data))
        self.assertEqual(jellyfin.apply(self.folder, jellyfin.TV), [])
        self.assertEqual(self.sections()["video"]["cache"], 150)
        self.assertEqual(sorted(jellyfin.apply(self.folder, jellyfin.TV, force=True)), ["subtitles.border_size", "video.cache"])
        self.assertEqual(self.sections()["video"]["cache"], 500)
        data = json.loads(self.conf.read_text())
        data["sections"]["video"]["hardwareDecoding"] = "copy"
        self.conf.write_text(json.dumps(data))
        self.assertEqual(jellyfin.apply(self.folder, jellyfin.TV), [])
        self.assertEqual(self.sections()["video"]["hardwareDecoding"], "copy")

    def test_the_sound_follows_the_device_while_untouched(self):
        receiver = hdmiaudio.Plan("hdmi", "7.1,5.1,2.0", frozenset({"ac3", "truehd"}))
        jellyfin.apply(self.folder, jellyfin.sound(receiver))
        audio = self.sections()["audio"]
        self.assertEqual((audio["devicetype"], audio["channels"], audio["passthrough.truehd"], audio["passthrough.dts"]),
                         ("hdmi", "7.1,5.1,2.0", True, False))
        jellyfin.apply(self.folder, jellyfin.sound(hdmiaudio.STEREO_PLAN))
        self.assertEqual(self.sections()["audio"]["devicetype"], "basic")
        data = json.loads(self.conf.read_text())
        data["sections"]["audio"]["channels"] = "5.1,2.0"
        self.conf.write_text(json.dumps(data))
        jellyfin.apply(self.folder, jellyfin.sound(receiver))
        self.assertEqual((self.sections()["audio"]["channels"], self.sections()["audio"]["devicetype"]), ("5.1,2.0", "hdmi"))

    def test_a_choice_of_sound_stays_after_a_start_whose_device_matched_it(self):
        soundbar = hdmiaudio.Plan("hdmi", "5.1,2.0", frozenset({"ac3"}))
        jellyfin.apply(self.folder, jellyfin.sound(soundbar))
        data = json.loads(self.conf.read_text())
        data["sections"]["audio"].update({"devicetype": "basic", "channels": "2.0", "passthrough.ac3": False})
        self.conf.write_text(json.dumps(data))
        for plan in (soundbar, hdmiaudio.STEREO_PLAN, soundbar):
            self.assertEqual(jellyfin.apply(self.folder, jellyfin.sound(plan)), [])
            self.assertEqual(self.sections(), data["sections"])

    def test_the_sound_still_follows_the_device_after_its_record_was_lost(self):
        soundbar = hdmiaudio.Plan("hdmi", "5.1,2.0", frozenset({"ac3"}))
        jellyfin.apply(self.folder, jellyfin.sound(soundbar))
        (self.folder / jellyfin.RECORD).unlink()
        self.assertEqual(jellyfin.apply(self.folder, jellyfin.sound(soundbar)), [])
        jellyfin.apply(self.folder, jellyfin.sound(hdmiaudio.STEREO_PLAN))
        self.assertEqual((self.sections()["audio"]["devicetype"], self.sections()["audio"]["channels"]), ("basic", "2.0"))

    def test_a_file_that_is_not_jellyfins_json_is_left_alone(self):
        self.conf.write_text("not json")
        self.assertEqual(jellyfin.apply(self.folder, jellyfin.TV), [])
        self.assertEqual(self.conf.read_text(), "not json")
        self.conf.write_text(json.dumps({"version": 7, "sections": []}))
        self.assertEqual(jellyfin.apply(self.folder, jellyfin.TV), [])

    def test_a_damaged_record_of_what_was_written_counts_as_none(self):
        for damaged in (None, 3, "x", ["video.cache"]):
            self.conf.unlink(missing_ok=True)
            (self.folder / jellyfin.RECORD).write_text(json.dumps({"settings": damaged}))
            self.assertEqual(len(jellyfin.apply(self.folder, jellyfin.TV)), len(jellyfin.TV))

    def test_the_remotes_buttons_get_a_key_map_of_their_own(self):
        self.assertTrue(jellyfin.place_key_map(self.folder))
        self.assertFalse(jellyfin.place_key_map(self.folder))
        found = json.loads((self.folder / "inputmaps" / "nonsteamapps-tv-remote.json").read_text())
        self.assertEqual((found["name"], found["idmatcher"]), ("NonSteamApps TV remote", "Keyboard.*"))
        self.assertEqual(found["mapping"], {"Red": "cycle_subtitles", "Green": "cycle_audio", "Yellow": "step_backward",
                                            "Blue": "step_forward", "Channel Up": "step_forward", "Channel Down": "step_backward"})
