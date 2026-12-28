import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _fakes
import _paths
from nonsteamapps import builds, longshot
from nonsteamapps.config import Paths

BASE = "https://git.magicbean.dev/MagicBeanDev/LongshotLauncher/releases/download/v2.3.0"


@unittest.skipUnless(shutil.which("openssl"), "openssl is not installed")
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = _fakes.make_longshot_launcher(self.tmp)
        self.runtime = longshot.Runtime(self.tmp / "longshot" / "shared", self.archive.with_name("key.pem"))
        self.data = self.runtime.root / "Longshot"

    def test_the_newest_stable_release_is_downloaded_from_its_forge_with_its_signed_checksums(self):
        releases = [{"tag_name": "nightly-356-ebf31853", "prerelease": True}, {"tag_name": "v2.3.0", "assets": [
            {"name": self.archive.name, "size": self.archive.stat().st_size, "browser_download_url": f"{BASE}/{self.archive.name}"}]}]
        fetched = []

        def download(url, target, *_args, **_options):
            fetched.append(url)
            shutil.copyfile(self.archive.with_name(url.rsplit("/", 1)[1]), target)
            return ""

        with mock.patch("nonsteamapps.builds.net.fetch_text", return_value=json.dumps(releases)) as asked, \
                mock.patch("nonsteamapps.net.download", side_effect=download):
            self.assertEqual(self.runtime.install(), "v2.3.0")
        self.assertTrue(all(call.args[0].startswith("https://git.magicbean.dev/api/v1/repos/MagicBeanDev/LongshotLauncher/releases")
                            for call in asked.call_args_list))
        self.assertEqual(fetched, [f"{BASE}/{name}" for name in (self.archive.name, "SHA256SUMS", "SHA256SUMS.sig")])
        self.assertEqual(self.runtime.current(), "v2.3.0")
        self.assertFalse(self.runtime.downloads.exists() and any(self.runtime.downloads.iterdir()))

    def test_it_is_installed_in_its_portable_mode(self):
        self.runtime.install(self.archive)
        self.assertEqual(sorted(path.name for path in self.data.iterdir()), [".portable", "cache", "data"])

    def test_a_download_the_project_did_not_sign_is_refused(self):
        sums = self.archive.with_name("SHA256SUMS")
        listed = sums.read_text()
        changes = {
            "does not have the SHA-256": lambda: self.archive.write_bytes(self.archive.read_bytes() + b"changed"),
            "not signed with the project's key": lambda: sums.write_text(f"{builds.sha256(self.archive)}  {self.archive.name}\n"),
            "are not beside it": sums.unlink,
        }
        self.assertIn(self.archive.name, listed)
        for reason, change in changes.items():
            with self.subTest(reason=reason):
                change()
                with self.assertRaisesRegex(builds.BuildError, reason):
                    self.runtime.install(self.archive)
                self.assertFalse(self.runtime.present())

    def test_a_launcher_that_updated_itself_is_told_apart_and_left_alone(self):
        self.runtime.install(self.archive)
        self.runtime.program.write_bytes(b"\x7fELF newer")
        self.assertEqual(self.runtime.current(), longshot.UPDATED)

    def test_putting_the_launcher_back_leaves_saves(self):
        self.runtime.install(self.archive)
        (self.data / "data" / "save").write_text("mine")
        self.runtime.program.unlink()
        self.assertIsNone(self.runtime.current())
        self.runtime.install(self.archive)
        self.assertEqual((self.data / "data" / "save").read_text(), "mine")

    def test_removal_keeps_saves_and_the_owners_files_and_deletes_the_cache(self):
        self.runtime.install(self.archive)
        (self.data / "data" / "save").write_text("mine")
        (self.data / "cache" / "object").write_text("made")
        self.runtime.remove()
        self.assertEqual(sorted(path.name for path in self.data.iterdir()), [".portable", "data"])
        (self.data / "data" / "save").unlink()
        (self.runtime.root / "game.nup").write_text("dump")
        self.runtime.remove()
        self.assertEqual([path.name for path in self.runtime.root.iterdir()], ["game.nup"])

    def test_an_unused_one_leaves_no_folder(self):
        self.runtime.install(self.archive)
        self.runtime.remove()
        self.assertFalse(self.runtime.root.exists())

    def test_it_is_not_installed_on_a_steam_frame(self):
        with _paths.on_device("steam-frame"), self.assertRaisesRegex(builds.BuildError, "only on x86-64 devices, not on this Steam Frame"):
            self.runtime.install(self.archive)

    def test_nonsteamapps_has_the_projects_key(self):
        self.assertTrue(Paths.detect().longshot_key.read_text().startswith("-----BEGIN PUBLIC KEY-----"))


if __name__ == "__main__":
    unittest.main()
