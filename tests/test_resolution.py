import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _fakes
import _paths
from nonsteamapps import apps, device, resolution

ACCOUNT, YOUTUBE, EDEN = 111, 4000000001, 2863311530
MACHINE, DECK, FRAME = device.Device("Fremont"), device.Device("Jupiter"), device.Device(device.FRAME_BOARD, device.ARM64)


def shortcut(appid, **keys):
    lines = "".join(f'\t\t\t\t\t\t"{key}"\t\t"{value}"\n' for key, value in keys.items())
    return f'\t\t\t\t\t"{appid}"\n\t\t\t\t\t{{\n{lines}\t\t\t\t\t}}\n'


def with_shortcuts(*entries):
    """Steam's file with these shortcuts, where Steam puts them."""
    end = b'\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n\t"WebStorage"'
    head, tail = _fakes.LOCALCONFIG.split(end)
    return head + b'\t\t\t\t}\n\t\t\t\t"Shortcuts"\n\t\t\t\t{\n' + "".join(entries).encode() + end + tail


class ResolutionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "userdata" / str(ACCOUNT) / "config").mkdir(parents=True)
        self.path = _fakes.make_localconfig(self.root, ACCOUNT)
        self.path.chmod(0o600)
        self.backup = self.path.with_name("localconfig.vdf.nonsteamapps.bak")

    def assign(self, dry_run=False, **wanted):
        return resolution.assign(self.root, ACCOUNT, {{"youtube": YOUTUBE, "eden": EDEN}[name]: value for name, value in wanted.items()}, dry_run)

    def test_an_app_gets_the_tvs_resolution_where_steam_keeps_it_and_the_rest_stays_byte_for_byte(self):
        self.assertEqual(self.assign(youtube=True, eden=False), [YOUTUBE])
        self.assertEqual(self.path.read_bytes(), with_shortcuts(shortcut(YOUTUBE, ResolutionOverride2="Native", nonsteamapps="Native")))
        self.assertEqual(self.backup.read_bytes(), _fakes.LOCALCONFIG)
        self.assertEqual([path.stat().st_mode & 0o777 for path in (self.path, self.backup)], [0o600, 0o600])

    def test_nothing_is_written_where_nothing_changes(self):
        self.assign(youtube=True)
        self.backup.unlink()
        self.assertEqual(self.assign(youtube=True, eden=False), [])
        self.assertFalse(self.backup.exists())

    def test_a_dry_run_says_what_would_change_and_writes_nothing(self):
        self.assertEqual(self.assign(youtube=True, eden=True, dry_run=True), [YOUTUBE, EDEN])
        self.assertEqual(self.path.read_bytes(), _fakes.LOCALCONFIG)
        self.assertFalse(self.backup.exists())

    def test_what_nonsteamapps_chose_is_taken_back_and_the_file_is_as_steam_left_it(self):
        self.assign(youtube=True, eden=True)
        self.assertEqual(self.assign(youtube=False), [YOUTUBE])
        self.assertEqual(self.path.read_bytes(), with_shortcuts(shortcut(EDEN, ResolutionOverride2="Native", nonsteamapps="Native")))
        self.assertEqual(self.assign(youtube=False, eden=False), [EDEN])
        self.assertEqual(self.path.read_bytes(), _fakes.LOCALCONFIG)

    def test_a_resolution_chosen_in_steam_stays(self):
        for keys in ({"ResolutionOverride2": "1920x1080"}, {"ResolutionOverride2": "Default"}, {"ResolutionOverride2": "Native"},
                     {"ResolutionOverride": "1280x720"}, {"resolutionoverride2": "1920x1080"}):
            with self.subTest(keys=keys):
                before = with_shortcuts(shortcut(YOUTUBE, **keys))
                self.path.write_bytes(before)
                self.assertEqual((self.assign(youtube=True), self.assign(youtube=False)), ([], []))
                self.assertEqual(self.path.read_bytes(), before)

    def test_the_mark_beside_a_resolution_chosen_in_steam_since_goes_without_counting_as_a_change(self):
        for value, native in (("1920x1080", True), ("1920x1080", False), ("Default", True), ("Default", False)):
            with self.subTest(value=value, native=native):
                self.path.write_bytes(with_shortcuts(shortcut(YOUTUBE, ResolutionOverride2=value, nonsteamapps="Native")))
                self.assertEqual((self.assign(youtube=native, dry_run=True), self.assign(youtube=native)), ([], []))
                self.assertEqual(self.path.read_bytes(), with_shortcuts(shortcut(YOUTUBE, ResolutionOverride2=value)))

    def test_a_shortcut_that_is_gone_keeps_nothing_of_nonsteamapps(self):
        ours, others = {"ResolutionOverride2": "Native", "nonsteamapps": "Native"}, {"ResolutionOverride2": "Native"}
        self.path.write_bytes(with_shortcuts(shortcut(YOUTUBE, **ours), shortcut(7, ResolutionOverride2="1280x800", nonsteamapps="Native"),
                                             shortcut(8, **others), shortcut(EDEN, **ours)))
        self.assertEqual([resolution.assign(self.root, ACCOUNT, {}, dry_run, there=[EDEN]) for dry_run in (True, False)], [[], []])
        self.assertEqual(self.path.read_bytes(), with_shortcuts(shortcut(7, ResolutionOverride2="1280x800"), shortcut(8, **others), shortcut(EDEN, **ours)))

    def test_a_shortcut_with_a_new_app_id_keeps_what_steam_had_of_it(self):
        chosen, there = {"ResolutionOverride": "1920x1080", "ResolutionOverrideInternalDisplay": "1"}, shortcut(EDEN, ResolutionOverride2="Default")
        self.path.write_bytes(with_shortcuts(shortcut(7, **chosen), shortcut(8, ResolutionOverride2="1280x720"), there))
        self.assertEqual(resolution.assign(self.root, ACCOUNT, {YOUTUBE: True, EDEN: True}, moved={7: YOUTUBE, 8: EDEN, 9: 10}), [])
        self.assertEqual(self.path.read_bytes(), with_shortcuts(shortcut(8, ResolutionOverride2="1280x720"), there, shortcut(YOUTUBE, **chosen)))

    def test_another_shortcut_and_what_else_steam_keeps_of_the_app_stay(self):
        other = shortcut(7, ResolutionOverride2="1280x800")
        self.path.write_bytes(with_shortcuts(other, shortcut(YOUTUBE, ResolutionOverrideInternalDisplay="0")))
        self.assertEqual(self.assign(youtube=True), [YOUTUBE])
        self.assertEqual(self.path.read_bytes(), with_shortcuts(other, shortcut(YOUTUBE, ResolutionOverrideInternalDisplay="0", ResolutionOverride2="Native",
                                                                                nonsteamapps="Native")))
        self.assertEqual(self.assign(youtube=False), [YOUTUBE])
        self.assertEqual(self.path.read_bytes(), with_shortcuts(other, shortcut(YOUTUBE, ResolutionOverrideInternalDisplay="0")))

    def test_steam_may_spell_the_names_in_any_case(self):
        self.path.write_bytes(with_shortcuts(shortcut(YOUTUBE, ResolutionOverride2="Default")).replace(b'"Shortcuts"', b'"shortcuts"').replace(b'"Valve"', b'"valve"'))
        self.assertEqual(self.assign(youtube=True, eden=True), [EDEN])
        self.assertNotIn(b'"Shortcuts"', self.path.read_bytes())

    def test_an_account_that_steam_has_not_opened_yet_is_left_alone(self):
        self.path.unlink()
        self.assertEqual(self.assign(youtube=True), [])
        self.assertFalse(self.path.exists())
        self.assertEqual(resolution.described(self.root, ACCOUNT), {})

    def test_a_file_that_cannot_be_read_or_written_is_left_as_it_is(self):
        for text in (b"", b'"UserLocalConfigStore"\n{\n\t"friends"\n\t{\n', b'"InstallConfigStore"\n{\n}\n'):
            with self.subTest(text=text):
                self.path.write_bytes(text)
                self.assertIsNone(self.assign(youtube=True))
                self.assertEqual(self.path.read_bytes(), text)
                self.assertEqual(resolution.described(self.root, ACCOUNT), {})

    def test_a_full_disk_leaves_the_file_and_the_last_backup_as_they_were(self):
        self.assign(youtube=True)
        before = self.path.read_bytes()
        with mock.patch("os.fsync", side_effect=OSError("No space left on device")):
            self.assertIsNone(self.assign(eden=True))
        self.assertEqual((self.path.read_bytes(), self.backup.read_bytes()), (before, _fakes.LOCALCONFIG))
        self.assertEqual({path.name for path in self.path.parent.iterdir()}, {self.path.name, self.backup.name})

    def test_a_read_only_file_changes_more_than_once(self):
        self.path.chmod(0o400)
        self.assertEqual((self.assign(youtube=True), self.assign(youtube=False)), ([YOUTUBE], [YOUTUBE]))
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mode & 0o777), (_fakes.LOCALCONFIG, 0o400))

    def test_doctors_words_for_each_shortcut(self):
        self.path.write_bytes(with_shortcuts(shortcut(7, ResolutionOverride="1280x800"), shortcut(8, LaunchOptions="x")))
        self.assign(youtube=True)
        self.assertEqual(resolution.described(self.root, ACCOUNT), {7: "1280x800, chosen in Steam", YOUTUBE: "Native, set by NonSteamApps"})


class WhichAppsTests(unittest.TestCase):
    def covered(self, value, here=MACHINE):
        return [app.id for app in apps.APPS if resolution.applies(value, app, here)]

    def test_apps_that_run_or_stream_games_keep_steams_resolution(self):
        for here in (MACHINE, DECK):
            self.assertEqual([app.id for app in apps.APPS if app.id not in self.covered(None, here)],
                             ["prism", "eden", "edennx2", "lichii", "kytyps5", "recompia", "longshot", "chiaki", "bottles"])
        self.assertEqual(self.covered("default"), self.covered(None))

    def test_the_setting_chooses_others(self):
        self.assertEqual((self.covered("off"), self.covered("youtube, eden")), ([], ["youtube", "eden"]))
        self.assertEqual(self.covered("all", DECK), [app.id for app in apps.APPS])

    def test_a_steam_frame_has_no_tv(self):
        self.assertEqual((self.covered(None, FRAME), self.covered("youtube", FRAME)), ([], ["youtube"]))


if __name__ == "__main__":
    unittest.main()
