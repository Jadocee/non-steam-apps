import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _paths
from nonsteamapps import hdmiaudio

TV = "monitor_present\t\t1\neld_valid\t\t1\nmonitor_name\t\tLG TV\nsad_count\t\t2\nsad0_coding_type\t[0x1] LPCM\nsad0_channels\t\t2\n" \
     "sad1_coding_type\t[0x2] AC-3\nsad1_channels\t\t6\n"
RECEIVER = "monitor_present\t\t1\neld_valid\t\t1\nmonitor_name\t\tAVR\nsad_count\t\t6\nsad0_coding_type\t[0x1] LPCM\nsad0_channels\t\t8\n" \
           "sad1_coding_type\t[0x2] AC-3\nsad1_channels\t\t6\nsad2_coding_type\t[0x7] DTS\nsad2_channels\t\t6\n" \
           "sad3_coding_type\t[0xa] E-AC-3/DD+ (Dolby Digital Plus)\nsad3_channels\t\t8\nsad4_coding_type\t[0xb] DTS-HD\nsad4_channels\t\t8\n" \
           "sad5_coding_type\t[0xc] MLP (Dolby TrueHD)\nsad5_channels\t\t8\n"
UNPLUGGED = "monitor_present\t\t0\neld_valid\t\t0\n"


def sink(channels=2, formats=("pcm",), name="alsa_output.pci-0000_03_00.1.hdmi-stereo", card="1", index=52):
    return {"index": index, "name": name, "sample_specification": f"s32le {channels}ch 48000Hz",
            "properties": {"alsa.card": card, "device.profile.name": name.rsplit(".", 1)[-1]}, "formats": list(formats)}


class FakePactl:
    def __init__(self, *sinks, default=None, refuse=()):
        self.sinks = list(sinks)
        self.default = default or (sinks[0]["name"] if sinks else "")
        self.refuse, self.calls = set(refuse), []

    def __call__(self, args):
        self.calls.append(list(args))
        if args[0] == "get-default-sink":
            return self.default + "\n"
        if list(args[:3]) == ["--format=json", "list", "sinks"]:
            return json.dumps(self.sinks)
        if args[0] == "set-sink-formats":
            for entry in self.sinks:
                if str(entry["index"]) == args[1]:
                    entry["formats"] = [part.strip() for part in args[2].split(";") if part.strip() not in self.refuse]
            return ""
        return None


class EldTests(unittest.TestCase):
    def test_the_formats_and_channels_a_device_reports_are_read(self):
        self.assertEqual(hdmiaudio.parse_eld(TV), hdmiaudio.Capabilities(2, frozenset({"ac3"}), "LG TV"))
        self.assertEqual(hdmiaudio.parse_eld(RECEIVER).codecs, frozenset({"ac3", "dts", "eac3", "dts-hd", "truehd"}))
        self.assertEqual(hdmiaudio.parse_eld(RECEIVER).channels, 8)
        self.assertIsNone(hdmiaudio.parse_eld(UNPLUGGED))
        self.assertEqual(hdmiaudio.parse_eld(TV).describe(), "LG TV plays PCM on 2 channels and Dolby Digital")

    def test_a_cards_outputs_are_read_and_only_those_with_a_device(self):
        with tempfile.TemporaryDirectory() as folder:
            card = Path(folder) / "card1"
            card.mkdir()
            (card / "eld#0.0").write_text(UNPLUGGED)
            self.assertIsNone(hdmiaudio.card_capabilities(1, Path(folder)))
            (card / "eld#0.1").write_text(RECEIVER)
            self.assertEqual(hdmiaudio.card_capabilities(1, Path(folder)).monitor, "AVR")
            (card / "eld#0.2").write_text(TV)
            both = hdmiaudio.card_capabilities(1, Path(folder))
            self.assertEqual((both.channels, both.codecs, both.monitor), (2, frozenset({"ac3"}), "AVR and LG TV"))


class PlanTests(unittest.TestCase):
    def sink(self, channels, hdmi=True):
        return hdmiaudio.Sink(52, "hdmi" if hdmi else "bluez_output", 1, channels, frozenset({"pcm"}), hdmi)

    def test_a_stereo_hdmi_output_passes_dolby_digital_and_dts_and_encodes_other_surround_sound(self):
        plan = hdmiaudio.plan(hdmiaudio.parse_eld(RECEIVER), self.sink(2))
        self.assertEqual((plan.device, plan.channels, plan.passthrough), ("spdif", "5.1,2.0", frozenset({"ac3", "dts"})))
        self.assertEqual(plan.formats, ("ac3-iec61937", "dts-iec61937"))
        self.assertEqual(hdmiaudio.plan(hdmiaudio.parse_eld(TV), self.sink(2)).passthrough, frozenset({"ac3"}))

    def test_a_surround_output_plays_pcm_on_its_channels_and_carries_the_high_rate_formats_only_on_eight(self):
        receiver = hdmiaudio.parse_eld(RECEIVER)
        seven = hdmiaudio.plan(receiver, self.sink(8))
        self.assertEqual((seven.device, seven.channels, seven.passthrough), ("hdmi", "7.1,5.1,2.0", receiver.codecs))
        five = hdmiaudio.plan(receiver, self.sink(6))
        self.assertEqual((five.channels, five.passthrough), ("5.1,2.0", frozenset({"ac3", "dts", "eac3"})))
        self.assertEqual(seven.describe(), "PCM up to 7.1, and Dolby Digital, Dolby Digital Plus, DTS, DTS-HD, Dolby TrueHD passed through")

    def test_stereo_elsewhere(self):
        self.assertEqual(hdmiaudio.plan(hdmiaudio.parse_eld(RECEIVER), self.sink(2, hdmi=False)), hdmiaudio.STEREO_PLAN)
        self.assertEqual(hdmiaudio.plan(None, self.sink(8)), hdmiaudio.STEREO_PLAN)
        plain = hdmiaudio.Capabilities(2, frozenset(), "TV")
        self.assertEqual(hdmiaudio.plan(plain, self.sink(2)), hdmiaudio.STEREO_PLAN)
        self.assertEqual(hdmiaudio.STEREO_PLAN.describe(), "stereo PCM")


class SinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "asound"
        (self.root / "card1").mkdir(parents=True)
        self.record = self.tmp / "state" / hdmiaudio.RECORD
        self.enterContext(mock.patch("nonsteamapps.hdmiaudio.ASOUND", self.root))

    def pactl(self, answers):
        self.enterContext(mock.patch("nonsteamapps.hdmiaudio._pactl", answers))
        return answers

    def test_pactls_json_is_read(self):
        self.pactl(FakePactl(sink(), sink(channels=8, name="alsa_output.usb.analog-surround-71", card="2", index=60, formats=["pcm", "ac3-iec61937"])))
        found = hdmiaudio.sinks()
        self.assertEqual([(entry.index, entry.card, entry.channels, entry.hdmi) for entry in found], [(52, 1, 2, True), (60, 2, 8, False)])
        self.assertEqual(found[1].formats, frozenset({"pcm", "ac3-iec61937"}))
        self.assertEqual(hdmiaudio.default_sink().index, 52)
        self.pactl(lambda args: None)
        self.assertIsNone(hdmiaudio.default_sink())
        self.pactl(lambda args: "not json")
        self.assertEqual(hdmiaudio.sinks(), [])

    def test_the_formats_needed_are_allowed_once_and_what_was_allowed_before_is_put_back(self):
        (self.root / "card1" / "eld#0.0").write_text(RECEIVER)
        pactl = self.pactl(FakePactl(sink(formats=["pcm", "mpeg-iec61937"])))
        plan, line = hdmiaudio.choose(self.record)
        self.assertEqual((plan.device, plan.passthrough), ("spdif", frozenset({"ac3", "dts"})))
        self.assertEqual(pactl.sinks[0]["formats"], ["pcm", "ac3-iec61937", "dts-iec61937", "mpeg-iec61937"])
        self.assertEqual(json.loads(self.record.read_text()), {"alsa_output.pci-0000_03_00.1.hdmi-stereo": ["mpeg-iec61937", "pcm"]})
        self.assertIn("AVR plays PCM on 8 channels and Dolby Digital", line)
        self.assertIn("sending Dolby Digital, DTS passed through, and other surround sound encoded to Dolby Digital", line)
        calls = len(pactl.calls)
        hdmiaudio.choose(self.record)
        self.assertFalse(any(call[0] == "set-sink-formats" for call in pactl.calls[calls:]))
        self.assertEqual(hdmiaudio.restore(self.record), ["alsa_output.pci-0000_03_00.1.hdmi-stereo"])
        self.assertEqual(pactl.sinks[0]["formats"], ["mpeg-iec61937", "pcm"])
        self.assertFalse(self.record.exists())
        self.assertEqual(hdmiaudio.restore(self.record), [])

    def test_a_format_the_sink_refuses_is_not_passed_through(self):
        (self.root / "card1" / "eld#0.0").write_text(RECEIVER)
        self.pactl(FakePactl(sink(), refuse={"dts-iec61937"}))
        plan, line = hdmiaudio.choose(self.record)
        self.assertEqual(plan.passthrough, frozenset({"ac3"}))
        self.assertIn("did not allow dts-iec61937", line)
        self.pactl(FakePactl(sink(), refuse={"dts-iec61937", "ac3-iec61937"}))
        plan, _ = hdmiaudio.choose(self.record)
        self.assertEqual(plan, hdmiaudio.STEREO_PLAN)

    def test_without_pipewire_hdmi_or_a_device_the_sound_is_stereo_and_nothing_is_changed(self):
        self.pactl(lambda args: None)
        self.assertEqual(hdmiaudio.choose(self.record)[0], hdmiaudio.STEREO_PLAN)
        speakers = self.pactl(FakePactl(sink(name="alsa_output.pci-0000_04_00.6.analog-stereo")))
        self.assertEqual(hdmiaudio.choose(self.record)[1], "sound: alsa_output.pci-0000_04_00.6.analog-stereo is not HDMI, so stereo")
        pactl = self.pactl(FakePactl(sink()))
        plan, line = hdmiaudio.choose(self.record)
        self.assertEqual((plan, line.endswith("so stereo")), (hdmiaudio.STEREO_PLAN, True))
        self.assertFalse(any(call[0] == "set-sink-formats" for call in pactl.calls + speakers.calls))
        self.assertFalse(self.record.exists())
