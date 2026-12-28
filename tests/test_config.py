import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import _fakes
import _paths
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
        for exe, tag in (("/opt/nsa/apps/0a1b2c3d/youtube", "0a1b2c3d"), ("/opt/nsa/apps/youtube", ""), ("/opt/nsa/apps/0a1b2c3d/vlc", None),
                         ("/home/old/.local/share/nonsteamapps/apps/0a1b2c3d/youtube", "0a1b2c3d"), ("/srv/other/apps/youtube", None),
                         ("/opt/nsa/apps/mine/youtube", None), ("/usr/bin/youtube", None), ("", None)):
            self.assertEqual(paths.link_tag(exe, "youtube"), tag, exe)
        self.assertEqual(paths.launcher, Path("/opt/nsa/bin/nonsteamapps"))


class MisreadTests(unittest.TestCase):
    """What a settings file says that NonSteamApps cannot understand."""

    KNOWN = ("youtube", "netflix", "vlc")

    def said(self, **settings):
        return config.misread(settings, self.KNOWN)

    def test_the_shipped_settings_are_all_understood(self):
        shipped = config.read_settings(_paths.ROOT / "src" / "share" / "config" / config.SETTINGS_FILE)
        self.assertEqual(config.misread(shipped, self.KNOWN), [])
        self.assertEqual(sorted(shipped), sorted(config.SETTINGS))

    def test_each_word_that_is_not_understood_says_what_applies(self):
        self.assertEqual(self.said(TV_SCALE="150%"), ["TV_SCALE=150% is neither auto nor a number from 0.5 to 4, so auto applies."])
        self.assertEqual(self.said(REMOTE_KEYBOARD="maybe"), ["REMOTE_KEYBOARD=maybe is neither on nor off, so on applies."])
        self.assertEqual(self.said(CLOSE_BEFORE_SLEEP="youtube, netflx"), ["CLOSE_BEFORE_SLEEP names netflx, which is not an app's ID; did you mean netflix?"])
        self.assertEqual(self.said(NATIVE_RESOLUTION="defualt"), ["NATIVE_RESOLUTION names defualt, which is not an app's ID; did you mean default?"])
        self.assertEqual(self.said(HELIUM_SCALE="2", TV_SCAL="2"), ["HELIUM_SCALE is not a setting.", "TV_SCAL is not a setting; did you mean TV_SCALE?"])

    def test_what_is_understood_says_nothing(self):
        self.assertEqual(self.said(TV_SCALE="1,5", REMOTE_KEYBOARD="Off", CLOSE_BEFORE_SLEEP="youtube vlc", STEAM_COLLECTION="My apps", INVISIBLE_WHILE_RUNNING=""), [])

    def test_a_scale_with_a_decimal_comma_is_a_number(self):
        self.assertEqual([config.scale(value) for value in ("1,5", "2", "4", "150%", "150", "0", "nan", "auto")], [1.5, 2.0, 4.0] + [None] * 5)

    def test_a_switch_that_is_not_understood_keeps_its_default(self):
        self.assertTrue(config.enabled("maybe", default=True))
        self.assertFalse(config.enabled("maybe", default=False))


class DefaultsTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.shipped = self.dir / "shipped.conf"
        self.target = self.dir / "cfg" / "nonsteamapps.conf"
        self.shipped.write_text("A=1\n")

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

    def test_a_full_disk_leaves_no_empty_file_that_would_pass_for_an_edited_one(self):
        with self.assertRaises(OSError), _fakes.full_disk():
            config.install_defaults(self.shipped, self.target)
        self.assertFalse(self.target.exists())
        config.install_defaults(self.shipped, self.target)
        self.shipped.write_text("A=2\n")
        with self.assertRaises(OSError), _fakes.full_disk():
            config.install_defaults(self.shipped, self.target)
        self.assertEqual(self.target.read_text(), "A=1\n")
        self.assertIn("Updated", config.install_defaults(self.shipped, self.target))

    def test_a_linked_file_stays_a_link(self):
        real = self.dir / "dotfiles.conf"
        real.write_text("A=1\n")
        self.target.parent.mkdir()
        self.target.symlink_to(real)
        config.install_defaults(self.shipped, self.target)
        self.shipped.write_text("A=2\n")
        self.assertIn("Updated", config.install_defaults(self.shipped, self.target))
        self.assertEqual((self.target.is_symlink(), real.read_text()), (True, "A=2\n"))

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

    def test_two_commands_at_once_keep_what_the_other_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "apps.json"
            install = config.Record.load(path)
            for app_id in ("vlc", "signal"):
                install.add(app_id, installed_flatpak=True)
            install.set_opened_ports("localsend", {"public": ["1/tcp"]})
            install.save()
            other = config.Record.load(path)
            for app_id in ("vlc", "signal"):
                other.discard(app_id)
                other.forget_flatpak(app_id)
            other.set_opened_ports("localsend", {})
            other.add("youtube", installed_flatpak=True)
            other.save()
            install.add("element", installed_flatpak=True)
            install.add("signal", installed_flatpak=True)
            install.save()
            self.assertEqual(sorted(install.apps), ["element", "signal", "youtube"])
            install.discard("element")
            install.save()
            loaded = config.Record.load(path)
            self.assertEqual((sorted(loaded.apps), sorted(loaded.flatpaks)), (["signal", "youtube"], ["element", "signal", "youtube"]))
            self.assertEqual(loaded.opened_ports("localsend"), {})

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

    def test_corrupt_record_starts_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "apps.json"
            path.write_text("{not json")
            self.assertEqual(list(config.Record.load(path).apps), [])
