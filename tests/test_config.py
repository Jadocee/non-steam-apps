import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import _paths  # noqa: F401
from nonsteamapps import config


class SettingsTests(unittest.TestCase):
    def test_parses_values_and_ignores_noise(self):
        text = "# comment\nPROFILE_PER_STEAM_ACCOUNT=0\n  QUOTED = \"a b\" # note\nlower=1\nnot a setting\nEMPTY=\n"
        self.assertEqual(
            config.parse_settings(text),
            {"PROFILE_PER_STEAM_ACCOUNT": "0", "QUOTED": "a b", "EMPTY": ""},
        )

    def test_enabled_understands_common_spellings(self):
        self.assertTrue(all(config.enabled(value) for value in ("1", "yes", "On", "TRUE")))
        self.assertFalse(any(config.enabled(value) for value in ("0", "no", "off", "maybe")))
        self.assertTrue(config.enabled(None, default=True))
        self.assertTrue(config.enabled("  ", default=True))

    def test_a_setting_that_names_apps_covers_all_none_or_those_listed(self):
        for default in (True, False):
            self.assertEqual(config.covers(None, "youtube", default), default)
            self.assertEqual(config.covers(" Default ", "youtube", default), default)
        self.assertTrue(all(config.covers(value, "eden", False) for value in ("all", "On", "1", "eden", "youtube, Eden", "vlc eden")))
        self.assertFalse(any(config.covers(value, "eden", True) for value in ("", "off", "none", "0", "youtube", "edennx2")))

    def test_paths_follow_xdg_variables(self):
        environ = {"HOME": "/home/deck", "XDG_CONFIG_HOME": "/cfg", "XDG_STATE_HOME": "relative"}
        paths = config.Paths.detect(Path("/opt/nsa"), environ)
        self.assertEqual(paths.settings, Path("/cfg/nonsteamapps/nonsteamapps.conf"))
        self.assertEqual(paths.record, Path("/home/deck/.local/state/nonsteamapps/apps.json"))
        self.assertEqual(paths.systemd, Path("/cfg/systemd/user"))
        with mock.patch("nonsteamapps.device.tag", return_value="0a1b2c3d"):
            self.assertEqual(paths.app_link("youtube"), Path("/opt/nsa/apps/0a1b2c3d/youtube"))
        self.assertEqual(paths.shared_app_link("youtube"), Path("/opt/nsa/apps/youtube"))
        self.assertEqual(paths.launcher, Path("/opt/nsa/bin/nonsteamapps"))


class DefaultsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.shipped = self.dir / "shipped.conf"
        self.target = self.dir / "cfg" / "nonsteamapps.conf"
        self.shipped.write_text("A=1\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_new_defaults_replace_an_untouched_file_but_never_an_edited_one(self):
        self.assertEqual(config.install_defaults(self.shipped, self.target), "")
        self.shipped.write_text("A=2\n")
        self.assertIn("Updated", config.install_defaults(self.shipped, self.target))
        self.assertEqual(self.target.read_text(), "A=2\n")
        self.target.write_text("A=9\n")
        self.shipped.write_text("A=3\n")
        self.assertIn("Kept your", config.install_defaults(self.shipped, self.target))
        self.assertEqual(self.target.read_text(), "A=9\n")
        self.assertEqual(self.target.with_name("nonsteamapps.conf.default").read_text(), "A=3\n")

    def test_someone_who_edited_the_file_hears_of_new_defaults_once(self):
        config.install_defaults(self.shipped, self.target)
        self.target.write_text("A=9\n")
        self.assertEqual(config.install_defaults(self.shipped, self.target), "")
        self.assertFalse(self.target.with_name("nonsteamapps.conf.default").exists())
        self.shipped.write_text("A=3\n")
        self.assertIn("Kept your", config.install_defaults(self.shipped, self.target))
        self.assertEqual(config.install_defaults(self.shipped, self.target), "")

    def test_a_byte_that_is_not_utf_8_leaves_the_other_settings(self):
        self.target.parent.mkdir()
        self.target.write_bytes(b"# caf\xe9\nA=1\n")
        self.assertEqual(config.read_settings(self.target), {"A": "1"})


class RecordTests(unittest.TestCase):
    def test_round_trip_and_ownership_is_sticky(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state" / "apps.json"
            record = config.Record.load(path)
            self.assertEqual(list(record.apps), [])
            record.add("youtube", installed_flatpak=True)
            record.add("youtube", installed_flatpak=False)
            record.add("element", installed_flatpak=False)
            record.save()
            loaded = config.Record.load(path)
            self.assertEqual(list(loaded.apps), ["youtube", "element"])
            self.assertTrue(loaded.owns_flatpak("youtube"))
            self.assertFalse(loaded.owns_flatpak("element"))
            loaded.discard("youtube")
            self.assertEqual(list(loaded.apps), ["element"])
            self.assertTrue(loaded.owns_flatpak("youtube"))
            loaded.save()
            self.assertEqual(json.loads(path.read_text()), {"version": 1, "apps": {"element": {}}, "flatpaks": ["youtube"], "opened_ports": {},
                                                            "polkit_actions": {}})
            loaded.forget_flatpak("youtube")
            self.assertFalse(loaded.owns_flatpak("youtube"))

    def test_what_was_added_for_an_app_outlives_the_app_in_the_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "apps.json"
            record = config.Record.load(path)
            record.add("localsend", installed_flatpak=True)
            record.set_opened_ports("localsend", {"public": ["1/tcp"]})
            record.set_polkit_action("bitwarden", "/etc/a.policy")
            record.discard("localsend")
            record.save()
            loaded = config.Record.load(path)
            self.assertEqual((list(loaded.apps), loaded.opened_ports("localsend"), loaded.polkit_action("bitwarden")),
                             ([], {"public": ["1/tcp"]}, "/etc/a.policy"))
            loaded.set_opened_ports("localsend", {})
            loaded.set_polkit_action("bitwarden", "")
            loaded.save()
            self.assertEqual(json.loads(path.read_text()), {"version": 1, "apps": {}, "flatpaks": ["localsend"], "opened_ports": {}, "polkit_actions": {}})

    def test_a_record_from_before_3_5_0_keeps_what_nonsteamapps_installed_and_added(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "apps.json"
            path.write_text('{"version": 1, "apps": {"youtube": {"installed_flatpak": true, "opened_ports": {"public": ["1/tcp"]}}, '
                            '"element": {"installed_flatpak": false}, "bitwarden": {"polkit_action": "/etc/a.policy"}}, "flatpaks": ["vlc"]}')
            for step in ("read", "read again"):
                with self.subTest(step):
                    record = config.Record.load(path)
                    self.assertEqual([app for app in ("youtube", "element", "bitwarden", "vlc") if record.owns_flatpak(app)], ["youtube", "vlc"])
                    self.assertEqual((record.opened_ports("youtube"), record.polkit_action("bitwarden")), ({"public": ["1/tcp"]}, "/etc/a.policy"))
                    self.assertEqual(record.apps, {"youtube": {}, "element": {}, "bitwarden": {}})
                    record.save()

    def test_a_record_from_2_15_drops_its_list_of_offered_apps(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "apps.json"
            path.write_text('{"version": 1, "apps": {"youtube": {}}, "offered": ["youtube", "prism"]}')
            record = config.Record.load(path)
            self.assertEqual(list(record.apps), ["youtube"])
            record.save()
            self.assertEqual(json.loads(path.read_text()), {"version": 1, "apps": {"youtube": {}}, "flatpaks": [], "opened_ports": {}, "polkit_actions": {}})

    def test_corrupt_record_starts_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "apps.json"
            path.write_text("{not json")
            self.assertEqual(list(config.Record.load(path).apps), [])


if __name__ == "__main__":
    unittest.main()
