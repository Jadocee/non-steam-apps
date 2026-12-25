import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _fakes
import _paths
from nonsteamapps import builds, net
from nonsteamapps.builds import Build, BuildError
from nonsteamapps.helium import Runtime


def gpg(home, *args, **kwargs):
    return subprocess.run(
        ["gpg", "--batch", "--homedir", str(home), "--pinentry-mode", "loopback", "--passphrase", "", *args],
        capture_output=True, text=True, check=True, **kwargs,
    ).stdout


@unittest.skipUnless(shutil.which("gpg") and shutil.which("gpgv"), "needs gpg and gpgv")
class SignatureTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.keys = self.dir / "gnupg"
        self.keys.mkdir(mode=0o700)
        gpg(self.keys, "--quick-gen-key", "Test signer <signer@example.invalid>", "ed25519", "sign", "never")
        self.fingerprint = next(line.split(":")[9] for line in gpg(self.keys, "--with-colons", "--fingerprint").splitlines()
                                if line.startswith("fpr:"))
        (self.dir / "key.asc").write_text(gpg(self.keys, "--armor", "--export"))
        self.archive = _fakes.make_helium_archive(self.dir)
        gpg(self.keys, "--armor", "--detach-sign", "--output", f"{self.archive}.asc", str(self.archive))
        self.runtime = Runtime(self.dir / "helium", self.dir / "key.asc", fingerprint=self.fingerprint)

    def tearDown(self):
        subprocess.run(["gpgconf", "--homedir", str(self.keys), "--kill", "all"], capture_output=True, check=False)

    def test_a_signed_archive_installs(self):
        self.assertEqual(self.runtime.flaw(self.archive, Build("0.0.0.1")), "")
        self.assertEqual(self.runtime.install(self.archive), "0.0.0.1")
        self.assertEqual(self.runtime.current(), "0.0.0.1")
        self.assertTrue(os.access(self.runtime.executable, os.X_OK))

    def test_a_tampered_or_foreign_archive_is_refused(self):
        with open(self.archive, "ab") as handle:
            handle.write(b"tampered")
        with self.assertRaisesRegex(BuildError, "Helium 0.0.0.1 failed its check: it is not signed with Helium's key"):
            self.runtime.install(self.archive)
        self.assertIsNone(self.runtime.current())
        signed = self.dir / "signed"
        signed.mkdir()
        archive = _fakes.make_helium_archive(signed, "0.0.0.2")
        gpg(self.keys, "--armor", "--detach-sign", "--output", f"{archive}.asc", str(archive))
        stranger = Runtime(self.dir / "helium", self.dir / "key.asc", fingerprint="0" * 40)
        self.assertIn("not signed with Helium's key", stranger.flaw(archive, Build("0.0.0.2")))

    def test_a_release_comes_with_its_signature_and_is_installed_only_where_that_fits(self):
        release, asked = self.runtime.build("0.0.0.1"), []

        def download(url, target, progress=None):
            asked.append(url)
            shutil.copyfile(self.dir / url.rsplit("/", 1)[1], target)

        with mock.patch("nonsteamapps.net.download", side_effect=download), \
                mock.patch("nonsteamapps.helium.Runtime.latest", return_value=release):
            self.assertEqual(self.runtime.update(), "0.0.0.1")
            address = f"https://github.com/imputnet/helium-linux/releases/download/0.0.0.1/{self.archive.name}"
            self.assertEqual(asked, [f"{address}.asc", address])
            self.assertIsNone(self.runtime.update())
            self.archive.write_bytes(self.archive.read_bytes() + b"tampered")
            other = Runtime(self.dir / "other", self.dir / "key.asc", fingerprint=self.fingerprint)
            with self.assertRaisesRegex(BuildError, "not signed with Helium's key"):
                other.update()
        for runtime, current in ((self.runtime, "0.0.0.1"), (other, None)):
            self.assertEqual((runtime.current(), runtime.downloads.exists()), (current, False))

    def test_a_check_that_cannot_be_made_says_why(self):
        (self.dir / "key.asc").write_text("not a key")
        self.assertIn(f"gpg could not read Helium's key, {self.dir / 'key.asc'}", self.runtime.flaw(self.archive, Build("0.0.0.1")))
        with mock.patch("nonsteamapps.helium.shutil.which", return_value=None):
            self.assertIn("are not installed", self.runtime.flaw(self.archive, Build("0.0.0.1")))
        Path(f"{self.archive}.asc").unlink()
        self.assertIn(f"{self.archive.name}.asc, is not beside it", self.runtime.flaw(self.archive, Build("0.0.0.1")))


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runtime = Runtime(self.dir / "helium", self.dir / "missing.asc")
        self.enterContext(mock.patch("nonsteamapps.builds.ui"))

    def install(self, version):
        folder = self.dir / version
        folder.mkdir()
        return self.runtime.install(_fakes.make_helium_archive(folder, version), verify=False)

    def test_unsigned_archives_need_skip_verify(self):
        archive = _fakes.make_helium_archive(self.dir)
        with self.assertRaises(BuildError):
            self.runtime.install(archive)
        self.assertEqual(self.runtime.install(archive, verify=False), "0.0.0.1")

    def test_keeps_two_versions_and_rolls_back(self):
        for version in ("1.0.0.1", "1.0.1.1", "1.1.0.1"):
            self.install(version)
        self.assertEqual(self.runtime.versions(), ["1.1.0.1", "1.0.1.1"])
        self.assertEqual(self.runtime.current(), "1.1.0.1")
        self.assertEqual(self.runtime.rollback(), "1.0.1.1")
        self.assertEqual(self.runtime.current(), "1.0.1.1")
        with self.assertRaisesRegex(BuildError, "no older build of Helium"):
            self.runtime.rollback()
        self.assertEqual(self.runtime.current(), "1.0.1.1")
        self.install("1.2.0.1")
        self.assertEqual(self.runtime.versions(), ["1.2.0.1", "1.0.1.1"])
        self.assertEqual(self.runtime.rollback(), "1.0.1.1")

    def test_a_rollback_leads_away_from_a_version_that_is_damaged_or_gone(self):
        for version in ("1.0.0.1", "1.1.0.1"):
            self.install(version)
        (self.runtime.root / "1.1.0.1" / "helium").unlink()
        self.assertIsNone(self.runtime.current())
        self.assertEqual(self.runtime.rollback(), "1.0.0.1")
        self.assertEqual((self.runtime.current(), self.runtime.left()), ("1.0.0.1", ""))

    def test_versions_that_nonsteamapps_3_4_installed_sort_below_later_ones(self):
        for version in ("1.9.0.1", "1.10.0.1"):
            self.install(version)
            (self.runtime.root / version / builds.BUILD_RECORD).unlink()
        self.assertEqual(self.runtime.versions(), ["1.10.0.1", "1.9.0.1"])
        self.install("1.11.0.1")
        self.assertEqual(self.runtime.versions(), ["1.11.0.1", "1.10.0.1"])

    def test_the_weekly_update_leaves_out_the_version_a_rollback_left_until_a_newer_one_is_out(self):
        for version in ("1.0.0.1", "1.1.0.1"):
            self.install(version)
        self.runtime.rollback()
        with mock.patch.object(self.runtime, "latest", return_value=Build("1.1.0.1")):
            self.assertIsNone(self.runtime.update(asked=False))
            self.assertEqual((self.runtime.current(), self.runtime.left()), ("1.0.0.1", "1.1.0.1"))
            self.assertEqual(self.runtime.update(), "1.1.0.1")
            self.assertEqual((self.runtime.current(), self.runtime.left()), ("1.1.0.1", ""))
        self.runtime.rollback()
        with mock.patch.object(self.runtime, "latest", return_value=Build("1.2.0.1")), \
                mock.patch.object(self.runtime, "download", side_effect=lambda build: _fakes.make_helium_archive(self.dir, build.tag)), \
                mock.patch.object(self.runtime, "flaw", return_value=""):
            self.assertEqual(self.runtime.update(asked=False), "1.2.0.1")
            self.assertEqual(self.runtime.left(), "")

    def test_a_signature_that_cannot_be_downloaded_is_named(self):
        with mock.patch.object(net, "download", side_effect=OSError("HTTP Error 404: Not Found")), \
                self.assertRaisesRegex(BuildError, "could not download helium-1.1.0.1-x86_64_linux.tar.xz.asc: HTTP Error 404: Not Found"):
            self.runtime.install(build=Build("1.1.0.1"))
        self.assertFalse(self.runtime.downloads.exists())

    def test_rejects_archives_that_are_not_helium(self):
        bad = self.dir / "helium-2.0.0.1-x86_64_linux.tar.xz"
        (self.dir / "junk").mkdir()
        (self.dir / "junk" / "README").write_text("not a browser")
        subprocess.run(["tar", "-cJf", str(bad), "-C", str(self.dir), "junk"], check=True)
        with self.assertRaises(BuildError):
            self.runtime.install(bad, verify=False)
        with self.assertRaises(BuildError):
            self.runtime.install(self.dir / "browser.tar.xz", verify=False)
        self.assertEqual(self.runtime.versions(), [])

    def test_finds_the_latest_release_through_the_api_or_the_redirect(self):
        with mock.patch.object(net, "fetch_text", return_value='{"tag_name": "0.20.3.1"}'):
            self.assertEqual(self.runtime.latest().tag, "0.20.3.1")
        with mock.patch.object(net, "fetch_text", side_effect=OSError("403")), \
                mock.patch.object(net, "final_url", return_value="https://github.com/x/y/releases/tag/0.20.4.1"):
            self.assertEqual(self.runtime.latest().tag, "0.20.4.1")
        with mock.patch.object(net, "fetch_text", side_effect=OSError), \
                mock.patch.object(net, "final_url", side_effect=OSError("no network")):
            with self.assertRaisesRegex(BuildError, "GitHub could not be asked for Helium's latest release: no network"):
                self.runtime.latest()

    def test_update_installs_only_newer_releases(self):
        self.install("1.0.0.1")
        with mock.patch.object(Runtime, "latest", return_value=Build("1.0.0.1")):
            self.assertIsNone(self.runtime.update())
        newer = self.dir / "dl"
        newer.mkdir()
        archive = _fakes.make_helium_archive(newer, "1.1.0.1")
        with mock.patch.object(Runtime, "latest", return_value=Build("1.1.0.1")), \
                mock.patch.object(Runtime, "download", return_value=archive), \
                mock.patch.object(Runtime, "flaw", return_value=""):
            self.assertEqual(self.runtime.update(), "1.1.0.1")
        self.assertEqual(self.runtime.current(), "1.1.0.1")

    def test_asset_names_follow_helium_releases(self):
        self.assertEqual(self.runtime.asset("0.20.3.1"), "helium-0.20.3.1-x86_64_linux.tar.xz")
        with _paths.on_device("steam-frame"):
            self.assertEqual(self.runtime.asset("0.23.2.1"), "helium-0.23.2.1-arm64_linux.tar.xz")
        self.assertTrue(self.runtime.valid("0.20.3.1"))
        self.assertFalse(self.runtime.valid("latest"))
