import dataclasses
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import _fakes
from nonsteamapps import steam, vdf

ACCOUNT = 22202
OTHER = 39734273
EXE = "/home/deck/.local/share/nonsteamapps/apps/youtube"


def reference_crc32(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 if crc & 1 else 0)
    return crc ^ 0xFFFFFFFF


def make_steam(home: Path, accounts=(ACCOUNT, OTHER), recent=ACCOUNT) -> Path:
    root = home / ".local/share/Steam"
    for account in accounts:
        (root / "userdata" / str(account) / "config").mkdir(parents=True)
    users = "".join(
        f'"{steam.STEAM_ID64_BASE + account}" {{ "AccountName" "u{account}" '
        f'"MostRecent" "{1 if account == recent else 0}" "Timestamp" "{account}" }}\n'
        for account in accounts
    )
    (root / "config").mkdir(parents=True)
    (root / "config/loginusers.vdf").write_text(f'"users"\n{{\n{users}}}\n')
    (home / ".steam").mkdir()
    (home / ".steam/steam").symlink_to(root)
    return root


def make_artwork(directory: Path) -> Path:
    directory.mkdir(parents=True)
    for name in ("capsule.png", "wide.png", "hero.png", "logo.png", "icon.png"):
        (directory / name).write_bytes(b"\x89PNG fake " + name.encode())
    return directory


def spec(name="YouTube") -> steam.ShortcutSpec:
    return steam.ShortcutSpec(name=name, exe=EXE, start_dir=str(Path(EXE).parent))


class IdTests(unittest.TestCase):
    def test_appid_matches_reference_crc_with_top_bit(self):
        exe, name = '"/usr/bin/foo"', "Foo"
        expected = reference_crc32((exe + name).encode()) | 0x80000000
        self.assertEqual(steam.shortcut_appid(exe, name), expected)
        self.assertGreaterEqual(expected, 0x80000000)

    def test_sign_conversions(self):
        appid = 0x9ABCDEF0
        signed = steam.to_signed32(appid)
        self.assertLess(signed, 0)
        self.assertEqual(steam.to_unsigned32(signed), appid)

    def test_quote_helpers(self):
        self.assertEqual(steam.quote("/a b"), '"/a b"')
        self.assertEqual(steam.quote('"/a b"'), '"/a b"')
        self.assertEqual(steam.unquote(' "/a b" '), "/a b")



class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = make_steam(self.home)

    def test_finds_root_through_symlinks(self):
        self.assertEqual(steam.find_steam_root(home=self.home), self.root.resolve())

    def test_returns_none_without_steam(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertIsNone(steam.find_steam_root(home=Path(empty)))

    def test_account_selection(self):
        self.assertEqual(steam.account_ids(self.root), sorted([ACCOUNT, OTHER]))
        self.assertEqual(steam.most_recent_account(self.root), ACCOUNT)
        self.assertEqual(steam.select_accounts(self.root, "auto"), [ACCOUNT])
        self.assertEqual(steam.select_accounts(self.root, "all"), sorted([ACCOUNT, OTHER]))
        self.assertEqual(steam.select_accounts(self.root, str(steam.STEAM_ID64_BASE + OTHER)), [OTHER])
        with self.assertRaises(steam.SteamError):
            steam.select_accounts(self.root, "12")
        with self.assertRaises(steam.SteamError):
            steam.select_accounts(self.root, "everyone")

    def test_auto_falls_back_to_all_without_login_data(self):
        (self.root / "config/loginusers.vdf").unlink()
        self.assertEqual(steam.select_accounts(self.root, "auto"), sorted([ACCOUNT, OTHER]))


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = make_steam(self.tmp)

    def test_launch_account_prefers_the_shortcut_hint(self):
        self.assertEqual(steam.launch_account(self.root, str(OTHER)), OTHER)
        self.assertEqual(steam.launch_account(self.root, f" {steam.STEAM_ID64_BASE + OTHER} "), OTHER)
        self.assertEqual(steam.launch_account(None, str(OTHER)), OTHER)

    def test_launch_account_falls_back_to_most_recent_then_sole_account(self):
        for hint in (None, "", "abc", "0", "²", str(2**32)):
            self.assertEqual(steam.launch_account(self.root, hint), ACCOUNT, hint)
        (self.root / "config/loginusers.vdf").unlink()
        self.assertIsNone(steam.launch_account(self.root))
        shutil.rmtree(self.root / "userdata" / str(OTHER))
        self.assertEqual(steam.launch_account(self.root), ACCOUNT)
        self.assertIsNone(steam.launch_account(None))

    def test_account_names_prefer_persona_name(self):
        (self.root / "config/loginusers.vdf").write_text(
            f'"users" {{ "{steam.STEAM_ID64_BASE + ACCOUNT}" {{ "AccountName" "deck" "PersonaName" "Deck Owner" }}\n'
            f'"{steam.STEAM_ID64_BASE + OTHER}" {{ "AccountName" "guest" }} }}\n'
        )
        self.assertEqual(steam.account_names(self.root), {ACCOUNT: "Deck Owner", OTHER: "guest"})

    def test_library_folders_come_from_steams_list(self):
        self.assertEqual(steam.library_folders(self.root), [])
        (self.root / "steamapps").mkdir()
        (self.root / "steamapps" / "libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"/home/deck/.local/share/Steam"\n\t\t"apps"\n\t\t{\n\t\t}\n\t}\n'
            '\t"1"\n\t{\n\t\t"path"\t\t"/run/media/deck/SD Card"\n\t}\n\t"contentstatsid"\t\t"123"\n}\n'
        )
        self.assertEqual(steam.library_folders(self.root), [Path("/home/deck/.local/share/Steam"), Path("/run/media/deck/SD Card")])

    def test_merge_launch_options_keeps_user_options(self):
        merge = steam.merge_launch_options
        self.assertEqual(merge("", "--steam-account 5"), "--steam-account 5")
        self.assertEqual(merge("--verbose", "--steam-account 5"), "--steam-account 5 --verbose")
        self.assertEqual(merge("LANG=de %command% --verbose", "--steam-account 5"), "LANG=de %command% --steam-account 5 --verbose")
        self.assertEqual(merge("--steam-account=9 --verbose --steam-account 7", "--steam-account 5"), "--steam-account 5 --verbose")
        self.assertEqual(merge("%command% --steam-account 5", "--steam-account 5"), "%command% --steam-account 5")
        self.assertEqual(merge("--steam-account 9 --verbose", ""), "--verbose")
        self.assertEqual(merge("--steam-accounts 9", "--steam-account 5"), "--steam-account 5 --steam-accounts 9")


class ShortcutTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = make_steam(self.home)
        self.artwork = make_artwork(self.home / "art")
        self.config = steam.config_dir(self.root, ACCOUNT)

    def load_entries(self, account=ACCOUNT):
        data = steam.shortcuts_path(self.root, account).read_bytes()
        return vdf.loads_binary(data).get("shortcuts")

    def add(self, **kwargs):
        options = dict(
            artwork=steam.collect_artwork(self.artwork),
            logo_size=(45.0, 60.0),
        )
        options.update(kwargs)
        return _fakes.change(steam.add_shortcut, self.root, [ACCOUNT], options.pop("spec", spec()), **options)

    def test_adds_entry_with_steam_layout(self):
        [result] = self.add()
        self.assertTrue(result.created)
        self.assertEqual(result.appid, steam.shortcut_appid(f'"{EXE}"', "YouTube"))
        entries = self.load_entries()
        self.assertEqual(list(entries), ["0"])
        entry = entries.get("0")
        self.assertEqual(entry.type_of("appid"), vdf.INT32)
        self.assertEqual(steam.to_unsigned32(entry.get("appid")), result.appid)
        self.assertEqual(entry.get("Exe"), f'"{EXE}"')
        self.assertEqual(entry.get("StartDir"), f'"{Path(EXE).parent}"')
        self.assertEqual(entry.get("AllowDesktopConfig"), 1)
        self.assertEqual((entry.get("AllowOverlay"), entry.type_of("AllowOverlay")), (0, vdf.INT32))
        self.assertEqual(entry.get("icon"), str(self.config / "grid" / f"{result.appid}_icon.png"))
        self.assertIsInstance(entry.get("tags"), vdf.KeyValues)
        self.assertFalse(steam.shortcuts_path(self.root, OTHER).exists())

    def test_artwork_names_and_logo_position(self):
        [result] = self.add()
        grid = self.config / "grid"
        names = sorted(path.name for path in grid.iterdir())
        appid = result.appid
        self.assertEqual(names, sorted([
            f"{appid}p.png", f"{appid}.png", f"{appid}_hero.png",
            f"{appid}_logo.png", f"{appid}_icon.png", f"{appid}.json",
        ]))
        position = json.loads((grid / f"{appid}.json").read_text())
        self.assertEqual(position["nVersion"], 1)
        self.assertEqual(position["logoPosition"], {"pinnedPosition": "BottomLeft", "nWidthPct": 45.0, "nHeightPct": 60.0})
        self.assertEqual((grid / f"{appid}p.png").read_bytes(), (self.artwork / "capsule.png").read_bytes())

    def test_stale_artwork_with_other_extensions_is_replaced(self):
        [result] = self.add()
        grid = self.config / "grid"
        stale = grid / f"{result.appid}_hero.jpg"
        stale.write_bytes(b"old")
        self.add()
        self.assertFalse(stale.exists())

    def test_reinstall_updates_in_place_and_keeps_user_rename(self):
        [first] = self.add()
        shortcuts = steam.ShortcutsFile.load(self.config / "shortcuts.vdf")
        shortcuts.find(EXE)[0].set("AppName", "My Tube")
        shortcuts.save()
        [second] = self.add(spec=spec("YouTube"), overwrite=False)
        self.assertFalse(second.created)
        self.assertEqual(second.appid, first.appid)
        self.assertEqual(second.name, "My Tube")
        [third] = self.add(spec=spec("YouTube TV"), overwrite=True)
        self.assertEqual(third.name, "YouTube TV")
        self.assertEqual(third.appid, first.appid)
        self.assertEqual(len(self.load_entries()), 1)

    def test_preserves_other_shortcuts_and_matches_steam_casing(self):
        foreign = vdf.KeyValues()
        foreign.set("appid", -5, vdf.INT32)
        foreign.set("appname", "Emulator")
        foreign.set("exe", '"/usr/bin/emu"')
        foreign.set("CustomField", 1234, vdf.UINT64)
        ours = vdf.KeyValues()
        ours.set("appid", steam.to_signed32(0x80000123), vdf.INT32)
        ours.set("appname", "Old name")
        ours.set("exe", f'"{EXE}"')
        root = vdf.KeyValues()
        shortcuts = vdf.KeyValues()
        shortcuts.set("0", foreign, vdf.MAP)
        shortcuts.set("1", ours, vdf.MAP)
        root.set("shortcuts", shortcuts, vdf.MAP)
        (self.config / "shortcuts.vdf").write_bytes(vdf.dumps_binary(root))

        [result] = self.add(overwrite=False)
        self.assertEqual(result.appid, 0x80000123)
        entries = self.load_entries()
        self.assertEqual(list(entries), ["0", "1"])
        self.assertEqual(entries.get("0").get("CustomField"), 1234)
        self.assertEqual(entries.get("0").type_of("CustomField"), vdf.UINT64)
        self.assertEqual(list(entries.get("1"))[:3], ["appid", "appname", "exe"])
        self.assertEqual(entries.get("1").get("AppName"), "Old name")

    def test_duplicates_are_collapsed(self):
        shortcuts = steam.ShortcutsFile.load(self.config / "shortcuts.vdf")
        shortcuts.upsert(spec())
        shortcuts.shortcuts.set("1", steam._new_entry(0x80000001, spec("Dupe")), vdf.MAP)
        shortcuts.save()
        self.add()
        self.assertEqual(len(self.load_entries()), 1)

    def test_remove_renumbers_and_leaves_the_artwork_until_the_list_is_saved(self):
        other = steam.ShortcutSpec(name="Other", exe="/usr/bin/other", start_dir="/usr/bin")
        _fakes.change(steam.add_shortcut, self.root, [ACCOUNT], other)
        [result] = self.add()
        _fakes.change(steam.add_shortcut, self.root, [ACCOUNT], steam.ShortcutSpec("Third", "/usr/bin/third", "/usr/bin"))
        removed = _fakes.change(steam.remove_shortcut, self.root, [ACCOUNT, OTHER], EXE)
        self.assertEqual([item.appid for item in removed], [result.appid])
        entries = self.load_entries()
        self.assertEqual(list(entries), ["0", "1"])
        self.assertEqual([entries.get(key).get("AppName") for key in entries], ["Other", "Third"])
        self.assertEqual(len(list((self.config / "grid").iterdir())), 6)
        steam.remove_artwork(self.config / "grid", result.appid)
        self.assertEqual(list((self.config / "grid").iterdir()), [])
        self.assertTrue((self.config / ("shortcuts.vdf" + steam.BACKUP_SUFFIX)).exists())

    def test_shortcuts_that_share_a_number_stay_when_another_goes(self):
        games = [steam._new_entry(0x80000001, steam.ShortcutSpec(name, f"/usr/bin/{name}", "/usr/bin")) for name in ("first", "second")]
        root = vdf.KeyValues()
        root.set("shortcuts", vdf.KeyValues(), vdf.MAP)
        for number, entry in enumerate([*games, steam._new_entry(0x80000002, spec()), steam._new_entry(0x80000003, spec("Dupe"))]):
            root.get("shortcuts").set(f"#{number}", entry, vdf.MAP)
        path = self.config / "shortcuts.vdf"
        shared = re.sub(rb"#\d\x00", b"0\x00", vdf.dumps_binary(root))
        for change in (steam.ShortcutsFile.remove, lambda shortcuts, exe: shortcuts.upsert(spec())):
            path.write_bytes(shared)
            shortcuts = steam.ShortcutsFile.load(path)
            change(shortcuts, EXE)
            shortcuts.save()
            entries = self.load_entries()
            self.assertEqual(list(entries), [str(number) for number in range(len(entries))])
            self.assertEqual([entry.get("AppName") for entry in entries.values()][:2], ["first", "second"])
            self.assertLessEqual(len(entries), 3)

    def test_the_backup_of_a_list_that_a_crash_emptied_stays(self):
        path = self.config / "shortcuts.vdf"
        _fakes.change(steam.add_shortcut, self.root, [ACCOUNT], steam.ShortcutSpec("Game", "/usr/bin/game", "/usr/bin"))
        games = path.read_bytes()
        self.add()
        backup = path.with_name(path.name + steam.BACKUP_SUFFIX)
        self.assertEqual(backup.read_bytes(), games)
        for emptied in (b"", bytes(400), vdf.dumps_binary(steam.ShortcutsFile(path, vdf.KeyValues()).root)):
            path.write_bytes(emptied)
            self.add()
            self.assertEqual(len(self.load_entries()), 1)
            self.assertEqual(backup.read_bytes(), games)
        before = path.read_bytes()
        _fakes.change(steam.remove_shortcut, self.root, [ACCOUNT], EXE)
        self.assertEqual(backup.read_bytes(), before)

    def test_status_reports_installed_accounts(self):
        self.assertEqual(_fakes.change(steam.shortcut_status, self.root, [ACCOUNT, OTHER], EXE), [])
        [result] = self.add()
        [status] = _fakes.change(steam.shortcut_status, self.root, [ACCOUNT, OTHER], EXE)
        self.assertEqual((status.account, status.appid, status.name), (ACCOUNT, result.appid, "YouTube"))

    def test_refresh_turns_the_steam_overlay_off(self):
        self.add()
        shortcuts = steam.ShortcutsFile.load(self.config / "shortcuts.vdf")
        shortcuts.find(EXE)[0].set("AllowOverlay", 1, vdf.INT32)
        shortcuts.save()
        self.add()
        self.assertEqual(self.load_entries().get("0").get("AllowOverlay"), 0)

    def test_launch_options_name_each_account_and_keep_user_options(self):
        options = dataclasses.replace(spec(), launch_options=f"--steam-account {steam.ACCOUNT_PLACEHOLDER}")
        _fakes.change(steam.add_shortcut, self.root, [ACCOUNT, OTHER], options)
        for account in (ACCOUNT, OTHER):
            self.assertEqual(self.load_entries(account).get("0").get("LaunchOptions"), f"--steam-account {account}")
        shortcuts = steam.ShortcutsFile.load(self.config / "shortcuts.vdf")
        shortcuts.find(EXE)[0].set("LaunchOptions", f"LANG=de %command% --steam-account {OTHER}")
        shortcuts.save()
        _fakes.change(steam.add_shortcut, self.root, [ACCOUNT], options, overwrite=False)
        self.assertEqual(self.load_entries().get("0").get("LaunchOptions"), f"LANG=de %command% --steam-account {ACCOUNT}")
        _fakes.change(steam.add_shortcut, self.root, [ACCOUNT], options)
        self.assertEqual(self.load_entries().get("0").get("LaunchOptions"), f"--steam-account {ACCOUNT}")

    def test_a_refresh_keeps_artwork_the_user_chose_and_renews_its_own(self):
        record = steam.ArtworkRecord(self.home / "artwork.json")
        [result] = self.add(record=record)
        record.save()
        grid = self.config / "grid"
        (grid / f"{result.appid}_hero.png").write_bytes(b"chosen in Steam")
        (grid / f"{result.appid}p.png").unlink()
        (grid / f"{result.appid}p.jpg").write_bytes(b"from SteamGridDB")
        (self.artwork / "logo.png").write_bytes(b"a newer logo")
        (grid / f"{result.appid}.json").write_text('{"nVersion":1,"logoPosition":{"pinnedPosition":"UpperLeft"}}')
        record = steam.ArtworkRecord(self.home / "artwork.json")
        self.add(record=record, overwrite=False)
        self.assertEqual((grid / f"{result.appid}_hero.png").read_bytes(), b"chosen in Steam")
        self.assertEqual((grid / f"{result.appid}p.jpg").read_bytes(), b"from SteamGridDB")
        self.assertFalse((grid / f"{result.appid}p.png").exists())
        self.assertEqual((grid / f"{result.appid}_logo.png").read_bytes(), b"a newer logo")
        self.assertIn("UpperLeft", (grid / f"{result.appid}.json").read_text())
        self.add(record=record)
        self.assertEqual((grid / f"{result.appid}_hero.png").read_bytes(), (self.artwork / "hero.png").read_bytes())
        self.assertEqual((grid / f"{result.appid}p.png").read_bytes(), (self.artwork / "capsule.png").read_bytes())
        self.assertFalse((grid / f"{result.appid}p.jpg").exists())
        self.assertIn("BottomLeft", (grid / f"{result.appid}.json").read_text())

    def test_a_moved_shortcut_takes_the_new_links_app_id_with_its_name_and_artwork(self):
        record = steam.ArtworkRecord(self.home / "artwork.json")
        [old] = self.add(record=record)
        grid = self.config / "grid"
        (grid / f"{old.appid}p.png").unlink()
        (grid / f"{old.appid}p.jpg").write_bytes(b"from SteamGridDB")
        shortcuts = steam.ShortcutsFile.load(self.config / "shortcuts.vdf")
        shortcuts.find(EXE)[0].set("AppName", "My Tube")
        shortcuts.save()
        here = dataclasses.replace(spec(), exe=str(Path(EXE).parent / "0a1b2c3d" / "youtube"))
        self.assertTrue((grid / f"{old.appid}_hero.png").exists())
        new = steam.shortcut_appid(f'"{here.exe}"', "My Tube")
        self.assertNotEqual(new, old.appid)
        self.assertEqual(_fakes.change(steam.move_shortcut, self.root, [ACCOUNT, OTHER], [EXE], here, record), [(ACCOUNT, old.appid, new)])
        [entry] = self.load_entries().values()
        self.assertEqual((entry.get("Exe"), entry.get("AppName"), steam.to_unsigned32(entry.get("appid"))), (f'"{here.exe}"', "My Tube", new))
        self.assertEqual(entry.get("icon"), str(grid / f"{new}_icon.png"))
        self.assertEqual(sorted(path.name for path in grid.iterdir()),
                         sorted([f"{new}p.jpg", f"{new}.png", f"{new}_hero.png", f"{new}_logo.png", f"{new}_icon.png", f"{new}.json"]))
        self.assertEqual((grid / f"{new}p.jpg").read_bytes(), b"from SteamGridDB")
        self.assertIn(str(grid / f"{new}_hero.png"), record.files)
        self.assertNotIn(str(grid / f"{old.appid}_hero.png"), record.files)
        self.assertFalse(record.custom(grid / f"{new}_hero.png"))
        self.assertEqual(_fakes.change(steam.move_shortcut, self.root, [ACCOUNT], [EXE], here, record), [])

    def test_a_shortcut_already_on_the_new_link_wins_and_the_old_one_goes_with_its_artwork(self):
        [old] = self.add()
        here = dataclasses.replace(spec(), exe=str(Path(EXE).parent / "0a1b2c3d" / "youtube"))
        [new] = self.add(spec=here)
        self.assertEqual(_fakes.change(steam.move_shortcut, self.root, [ACCOUNT], [EXE], here), [])
        [entry] = self.load_entries().values()
        self.assertEqual(steam.to_unsigned32(entry.get("appid")), new.appid)
        self.assertFalse(any(path.name.startswith(str(old.appid)) for path in (self.config / "grid").iterdir()))

    def test_a_refresh_keeps_the_users_name_icon_and_options_but_not_the_overlay(self):
        [first] = self.add()
        shortcuts = steam.ShortcutsFile.load(self.config / "shortcuts.vdf")
        entry = shortcuts.find(EXE)[0]
        for key, value in (("AppName", "My Tube"), ("icon", "/home/deck/icons/tube.png"), ("LaunchOptions", "--steam-account 1 --debug-gpu")):
            entry.set(key, value)
        entry.set("AllowOverlay", 1, vdf.INT32)
        shortcuts.save()
        [kept] = self.add(overwrite=False)
        entry = self.load_entries().get("0")
        self.assertEqual(kept.name, "My Tube")
        self.assertEqual(
            (entry.get("icon"), entry.get("LaunchOptions"), entry.get("AllowOverlay")),
            ("/home/deck/icons/tube.png", "--debug-gpu", 0),
        )
        self.add()
        entry = self.load_entries().get("0")
        self.assertEqual(
            (entry.get("AppName"), entry.get("icon"), entry.get("LaunchOptions"), entry.get("AllowOverlay")),
            ("YouTube", str(self.config / "grid" / f"{first.appid}_icon.png"), "", 0),
        )

    def test_a_dry_run_writes_nothing_and_says_whether_the_shortcut_would_change(self):
        [planned] = self.add(dry_run=True)
        self.assertTrue(planned.changed)
        self.assertFalse((self.config / "shortcuts.vdf").exists())
        self.assertFalse((self.config / "grid").exists())
        self.add()
        shortcuts = steam.ShortcutsFile.load(self.config / "shortcuts.vdf")
        shortcuts.find(EXE)[0].set("AppName", "My Tube")
        shortcuts.save()
        stamp = (self.config / "shortcuts.vdf").stat().st_mtime_ns
        [refresh] = self.add(overwrite=False, dry_run=True)
        [install] = self.add(dry_run=True)
        self.assertEqual((refresh.changed, install.changed), (False, True))
        [artwork_only] = self.add(overwrite=False)
        self.assertFalse(artwork_only.changed)
        self.assertEqual((self.config / "shortcuts.vdf").stat().st_mtime_ns, stamp)

    def test_without_create_an_account_lacking_the_shortcut_is_left_alone(self):
        self.add()
        results = _fakes.change(steam.add_shortcut, self.root, [ACCOUNT, OTHER], spec(), create=False)
        self.assertEqual([result.account for result in results], [ACCOUNT])
        self.assertFalse(steam.shortcuts_path(self.root, OTHER).exists())

    def test_corrupt_file_is_reported(self):
        (self.config / "shortcuts.vdf").write_bytes(b"\x00shortcuts\x00\x01broken")
        with self.assertRaises(steam.SteamError):
            self.add()
