import errno
import fcntl
import json
import os
import shutil
import tarfile
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import _fakes
from nonsteamapps import builds, kyty

TAG = _fakes.KYTY_TAG
OLDER = "KytyPS5-2026-10-30-0123abc"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = _fakes.make_kyty_archive(self.tmp)

    def test_the_newest_release_with_a_linux_build_is_chosen(self):
        windows_only = {"tag_name": "KytyPS5-2026-11-03-1111111", "assets": [{"name": "KytyPS5-2026-11-03-1111111-Windows-x64.zip"}]}
        releases = [{"draft": True, "tag_name": "KytyPS5-2026-11-04-2222222"}, {"prerelease": True, "tag_name": "KytyPS5-2026-11-04-3333333"},
                    {"tag_name": "nightly"}, windows_only, _fakes.kyty_release(self.archive), _fakes.kyty_release(self.archive, OLDER)]
        build = kyty.Runtime(Path()).newest(releases)
        self.assertEqual((build.tag, build.size, build.sha256), (TAG, self.archive.stat().st_size, builds.sha256(self.archive)))
        self.assertTrue(build.url.startswith("https://github.com/KytyPS5/KytyPS5/releases/download/"))
        self.assertEqual(kyty.Runtime(Path()).describe(TAG), "2026-11-02 (dfec14a)")

    def test_a_build_without_githubs_checksum_or_from_elsewhere_is_refused(self):
        for digest in ("", "md5:0123", "sha256:XYZ", None):
            with self.subTest(digest=digest):
                release = _fakes.kyty_release(self.archive)
                release["assets"][1]["digest"] = digest
                with self.assertRaisesRegex(builds.BuildError, "no SHA-256"):
                    kyty.Runtime(Path()).newest([release])
        release = _fakes.kyty_release(self.archive)
        release["assets"][1]["browser_download_url"] = "https://example.org/kyty.tar.gz"
        with self.assertRaisesRegex(builds.BuildError, "not among"):
            kyty.Runtime(Path()).newest([release])
        with self.assertRaisesRegex(builds.BuildError, "has a build"):
            kyty.Runtime(Path()).newest([])

    def test_an_archive_may_only_hold_files_folders_and_links_inside_it(self):
        for name, kind, target in (("lib/up", tarfile.SYMTYPE, "../../outside"), ("lib/abs", tarfile.SYMTYPE, "/etc/passwd"),
                                   ("pipe", tarfile.FIFOTYPE, ""), ("lib/none", tarfile.LNKTYPE, "lib/missing"),
                                   ("lib/n\0ul", tarfile.REGTYPE, ""), ("lib/late", tarfile.REGTYPE, "")):
            with self.subTest(name=name):
                archive = self.tmp / f"{TAG}-Linux-x86_64.tar.gz"
                with tarfile.open(archive, "w:gz") as tar:
                    member = tarfile.TarInfo("member")
                    member.type, member.linkname = kind, target
                    member.pax_headers = {"path": name, "mtime": "1e300" if name == "lib/late" else "0"}
                    tar.addfile(member)
                with self.assertRaisesRegex(builds.BuildError, "could not unpack"):
                    kyty.Runtime(self.tmp / "kytyps5").install(archive, verify=False)

    def test_a_damaged_archive_is_refused_even_unchecked(self):
        data = bytearray(self.archive.read_bytes())
        data[len(data) // 2] ^= 1
        self.archive.write_bytes(data)
        with self.assertRaises((builds.BuildError, OSError)):
            kyty.Runtime(self.tmp / "kytyps5").install(self.archive, verify=False)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runtime = kyty.Runtime(self.dir / "kytyps5")
        self.archives = {tag: _fakes.make_kyty_archive(self.dir / tag, tag) for tag in (TAG, OLDER)}
        self.releases = [_fakes.kyty_release(self.archives[TAG])]
        patches = [
            mock.patch("nonsteamapps.builds.net.fetch_text", side_effect=lambda url, accept="": json.dumps(self.releases)),
            mock.patch("nonsteamapps.builds.net.download", side_effect=self.download),
        ]
        for patch in patches:
            self.enterContext(patch)
        self.downloads = []

    def download(self, url, target, progress=None):
        self.downloads.append(url)
        shutil.copyfile(self.archives[url.rsplit("/", 2)[-2]], target)

    def test_the_newest_build_is_downloaded_checked_unpacked_and_made_current(self):
        self.assertEqual(self.runtime.install(), TAG)
        self.assertEqual(self.runtime.current(), TAG)
        build = self.runtime.root / TAG
        self.assertTrue(os.access(build / kyty.LAUNCHER, os.X_OK))
        self.assertEqual(json.loads((build / builds.BUILD_RECORD).read_text()), {"tag": TAG, "sha256": builds.sha256(self.archives[TAG])})
        self.assertFalse(self.runtime.downloads.exists())
        self.assertEqual(self.runtime.install(), TAG)
        self.assertEqual(len(self.downloads), 1)
        self.assertIsNone(self.runtime.update())

    def test_the_release_marked_latest_wins_over_newer_ones_in_the_list(self):
        newer = "KytyPS5-2026-11-26-b3d8c04"
        self.archives[newer] = _fakes.make_kyty_archive(self.dir / newer, newer)
        self.releases = [_fakes.kyty_release(self.archives[newer], newer, "2026-11-26T19:06:00Z"), _fakes.kyty_release(self.archives[TAG])]
        latest = {"value": self.releases[1]}

        def answer(url, accept=""):
            return json.dumps(latest["value"] if url.endswith("/releases/latest") else self.releases)

        with mock.patch("nonsteamapps.builds.net.fetch_text", side_effect=answer):
            self.assertEqual(self.runtime.latest().tag, TAG)
            latest["value"] = {"tag_name": "KytyPS5-2026-11-01-9999999", "assets": []}
            self.assertEqual(self.runtime.latest().tag, newer)
            latest["value"] = {"message": "Not Found"}
            self.assertEqual(self.runtime.latest().tag, newer)
        with mock.patch("nonsteamapps.builds.net.fetch_text", side_effect=lambda url, accept="": (_ for _ in ()).throw(OSError("offline"))
                        if url.endswith("/releases/latest") else json.dumps(self.releases)):
            self.assertEqual(self.runtime.latest().tag, newer)

    def test_a_download_that_does_not_match_githubs_checksum_is_not_installed(self):
        self.releases = [_fakes.kyty_release(self.archives[TAG], digest="sha256:" + "f" * 64)]
        with self.assertRaisesRegex(builds.BuildError, "failed its check: the download does not have"):
            self.runtime.install()
        self.assertIsNone(self.runtime.current())
        self.assertEqual(self.runtime.versions(), [])

    def test_a_failed_download_is_reported_as_kytyps5s_own_error(self):
        with mock.patch("nonsteamapps.builds.net.download", side_effect=OSError("connection reset")):
            with self.assertRaisesRegex(builds.BuildError, "could not download .*connection reset"):
                self.runtime.install()
        self.assertIsNone(self.runtime.current())
        with mock.patch("nonsteamapps.builds.net.download", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            with self.assertRaisesRegex(builds.BuildError, r"could not download \S+: the disk is full$"):
                self.runtime.install()

    def test_updates_keep_the_build_before_for_a_rollback_and_prune_older_ones(self):
        self.releases = [_fakes.kyty_release(self.archives[OLDER], OLDER, "2026-10-30T08:00:00Z")]
        self.runtime.install()
        self.releases = [_fakes.kyty_release(self.archives[TAG])]
        self.assertEqual(self.runtime.update(), TAG)
        self.assertEqual(self.runtime.versions(), [TAG, OLDER])
        self.assertEqual(self.runtime.rollback(), OLDER)
        self.assertEqual(self.runtime.current(), OLDER)
        self.assertEqual(self.runtime.update(), TAG)
        third = "KytyPS5-2026-11-03-4444444"
        self.archives[third] = _fakes.make_kyty_archive(self.dir / third, third)
        self.releases = [_fakes.kyty_release(self.archives[third], third, "2026-11-03T08:00:00Z")]
        self.assertEqual(self.runtime.update(), third)
        self.assertEqual(self.runtime.versions(), [third, TAG])

    def test_a_rollback_leads_back_from_the_build_installed_last_whichever_that_is(self):
        self.runtime.install()
        long_ago = time.time() - 3600
        for archive, last, before in ((self.archives[OLDER], OLDER, TAG), (None, TAG, OLDER), (self.archives[OLDER], OLDER, TAG)):
            for tag in self.runtime.versions():
                os.utime(self.runtime.root / tag / builds.BUILD_RECORD, (long_ago, long_ago))
            self.assertEqual(self.runtime.install(archive, verify=archive is None), last)
            self.assertEqual((self.runtime.current(), self.runtime.versions()), (last, [last, before]))
            self.assertEqual((self.runtime.rollback(), self.runtime.current()), (before, before))
        self.assertEqual(len(self.downloads), 1)

    def test_an_install_waits_for_another_and_clears_what_an_interrupted_one_left(self):
        left = self.runtime.root / ".unpack.0123"
        left.mkdir(parents=True)
        (left / "half").write_bytes(b"unpacked")
        waiting = threading.Event()
        with mock.patch("nonsteamapps.builds.ui.info", side_effect=lambda message: "Waiting" in message and waiting.set()), \
                ThreadPoolExecutor(1) as pool, open(self.runtime.root / ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            install = pool.submit(self.runtime.install)
            self.assertTrue(waiting.wait(10))
            self.assertEqual((self.downloads, left.is_dir()), ([], True))
            fcntl.flock(lock, fcntl.LOCK_UN)
            self.assertEqual(install.result(10), TAG)
        self.runtime.downloads.mkdir()
        (self.runtime.downloads / "half.part").write_bytes(b"downloaded")
        self.runtime.install()
        self.assertEqual(sorted(path.name for path in self.runtime.root.iterdir()), [".lock", TAG, "current"])

    def test_an_archive_is_checked_against_github_unless_told_not_to(self):
        self.assertEqual(self.runtime.install(self.archives[TAG]), TAG)
        self.assertEqual(self.downloads, [])
        other = kyty.Runtime(self.dir / "offline")
        with mock.patch("nonsteamapps.builds.net.fetch_text", side_effect=OSError("offline")):
            with self.assertRaisesRegex(builds.BuildError, "could not read"):
                other.install(self.archives[TAG])
            self.assertEqual(other.install(self.archives[TAG], verify=False), TAG)
        renamed = self.dir / "kyty.tar.gz"
        shutil.copyfile(self.archives[TAG], renamed)
        with self.assertRaisesRegex(builds.BuildError, "not named like"):
            self.runtime.install(renamed)


class HomeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "kytyps5"
        self.runtime = kyty.Runtime(self.root)
        for tag in (TAG, OLDER):
            _fakes.make_kyty_build(self.root / tag)
        self.runtime.activate(TAG)
        self.home = self.tmp / "profiles" / "kytyps5" / "111"

    def test_an_accounts_folder_runs_the_current_build_and_keeps_its_own_data(self):
        launcher = self.runtime.prepare_home(self.home)
        self.assertEqual(launcher, self.home / kyty.LAUNCHER)
        build = self.root / TAG
        for name in (kyty.LAUNCHER, kyty.EMULATOR):
            self.assertFalse((self.home / name).is_symlink())
            self.assertTrue(os.path.samefile(self.home / name, build / name))
        self.assertEqual({os.readlink(self.home / name) for name in ("lib", "plugins", "qt.conf")},
                         {str(build / name) for name in ("lib", "plugins", "qt.conf")})
        self.assertFalse(os.path.lexists(self.home / kyty.UPDATER))
        (self.home / "_SaveData").mkdir()
        (self.home / kyty.SETTINGS_FILE).write_text("[MainDialog]\n")
        (self.home / "notes.txt").write_text("mine")
        self.runtime.activate(OLDER)
        (self.root / OLDER / "qt.conf").unlink()
        self.runtime.prepare_home(self.home)
        self.assertTrue(os.path.samefile(self.home / kyty.EMULATOR, self.root / OLDER / kyty.EMULATOR))
        self.assertEqual(os.readlink(self.home / "lib"), str(self.root / OLDER / "lib"))
        self.assertFalse(os.path.lexists(self.home / "qt.conf"))
        self.assertTrue((self.home / "_SaveData").is_dir())
        self.assertEqual((self.home / kyty.SETTINGS_FILE).read_text(), "[MainDialog]\n")
        self.assertEqual((self.home / "notes.txt").read_text(), "mine")

    def test_a_start_on_a_full_disk_works_and_forgets_no_link_so_that_the_next_build_takes_every_place(self):
        self.runtime.activate(OLDER)
        self.runtime.prepare_home(self.home)
        with _fakes.full_disk():
            self.runtime.prepare_home(self.home)
        self.runtime.activate(TAG)
        self.runtime.prepare_home(self.home)
        for name in (kyty.LAUNCHER, kyty.EMULATOR):
            self.assertTrue(os.path.samefile(self.home / name, self.root / TAG / name))

    def test_the_links_can_be_taken_out_again_leaving_the_data(self):
        self.runtime.prepare_home(self.home)
        (self.home / "_SaveData").mkdir()
        (self.home / kyty.SETTINGS_FILE).write_text("[MainDialog]\n")
        self.assertEqual(sorted(kyty.unlink_home(self.home)), ["kyty_emulator", "kyty_launcher", "lib", "plugins", "qt.conf"])
        self.assertEqual(sorted(path.name for path in self.home.iterdir()), ["Kyty.ini", "_SaveData"])
        self.assertEqual(kyty.unlink_home(self.home), [])

    def test_game_content_is_shared_by_every_accounts_folder_and_saves_are_not(self):
        games = self.home.parent / kyty.GAMES
        other = self.home.parent / "222"
        (self.home / "_DownloadData" / "PPSA00001").mkdir(parents=True)
        (self.home / "_SaveData").mkdir()
        self.assertEqual(kyty.share_game_data(self.home, games), [])
        self.assertEqual(kyty.share_game_data(other, games), [])
        for home in (self.home, other):
            self.assertEqual(os.readlink(home / "_DownloadData"), os.path.join("..", kyty.GAMES, "_DownloadData"))
            self.assertTrue((home / "_DownloadData" / "PPSA00001").is_dir())
            self.assertTrue((home / "_PipelineCache").is_dir())
        self.assertFalse((other / "_SaveData").exists())
        third = self.home.parent / "333"
        (third / "_PipelineCache").mkdir(parents=True)
        (third / "_PipelineCache" / "PPSA00001.bin").write_text("mine")
        (games / "_PipelineCache" / "PPSA00001.bin").write_text("shared")
        self.assertEqual(kyty.share_game_data(third, games), ["_PipelineCache"])
        self.assertEqual((third / "_PipelineCache" / "PPSA00001.bin").read_text(), "mine")
        self.assertTrue((third / "_DownloadData").is_symlink())

    def test_a_new_account_gets_the_game_folders_saved_last(self):
        older, newer, empty = (self.home.parent / name / kyty.SETTINGS_FILE for name in ("1", "2", "3"))
        for path, text in ((older, "[Launcher]\ngame_dirs = /old\n"), (newer, "[MainDialog]\ngame_dirs=/not-here\n[Launcher]\ngame_dirs=/run/media/deck/SD/PS5, /home/deck/PS5\n"),
                           (empty, "[Launcher]\nsize=0\n")):
            path.parent.mkdir(parents=True)
            path.write_text(text)
        os.utime(older, (1, 1))
        self.assertEqual(kyty.game_folders([older, newer, empty]), "/run/media/deck/SD/PS5, /home/deck/PS5")
        self.assertEqual(kyty.game_folders([older]), "/old")
        self.assertIsNone(kyty.game_folders([empty, self.home / "missing.ini"]))

    def test_a_users_own_file_in_the_folder_is_never_replaced(self):
        (self.home / "lib").mkdir(parents=True)
        (self.home / "lib" / "mine").write_text("")
        (self.home / "qt.conf").write_text("mine")
        for tag in (TAG, TAG, OLDER):
            self.runtime.activate(tag)
            self.runtime.prepare_home(self.home)
        self.assertEqual(sorted(kyty.unlink_home(self.home)), ["kyty_emulator", "kyty_launcher", "plugins"])
        self.assertTrue((self.home / "lib" / "mine").is_file())
        self.assertEqual((self.home / "qt.conf").read_text(), "mine")

    def test_the_programs_follow_the_build_even_where_the_record_of_the_links_is_damaged(self):
        self.runtime.prepare_home(self.home)
        (self.home / kyty.LINK_RECORD).write_text("[")
        self.runtime.activate(OLDER)
        self.runtime.prepare_home(self.home)
        for name in (kyty.LAUNCHER, kyty.EMULATOR):
            self.assertTrue(os.path.samefile(self.home / name, self.root / OLDER / name))

    @_fakes.not_emulated
    def test_a_build_runs_on_through_its_links_and_is_then_kept(self):
        (self.root / OLDER / kyty.EMULATOR).unlink()
        _fakes.sleeper(self.root / OLDER / kyty.EMULATOR)
        self.runtime.activate(OLDER)
        self.runtime.prepare_home(self.home)
        game = _fakes.sleeping(self.home / kyty.EMULATOR)
        self.addCleanup(game.wait)
        self.addCleanup(game.kill)
        self.assertTrue(self.runtime.in_use(OLDER))
        self.assertFalse(self.runtime.in_use(TAG))
