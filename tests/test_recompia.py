import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _fakes
import _paths
from nonsteamapps import builds, recompia


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runtime = recompia.Runtime(self.tmp / "recompia" / "shared")
        self.archive = _fakes.make_recompia_archive(self.tmp)
        self.release = {"tag_name": "v0.28.8", "assets": [{
            "name": self.archive.name, "size": self.archive.stat().st_size, "digest": f"sha256:{builds.sha256(self.archive)}",
            "browser_download_url": f"https://github.com/Dittobyte/Recompia/releases/download/v0.28.8/{self.archive.name}"}]}
        self.enterContext(mock.patch("nonsteamapps.builds.net.fetch_text", side_effect=lambda url, accept="": json.dumps([self.release])))

    def owned(self):
        (self.runtime.root / "save").mkdir()
        (self.runtime.root / "save" / "slot").write_text("mine")
        (self.runtime.root / "pkp.ini").write_text("[display]\n")

    def test_the_newest_release_is_chosen_past_betas_and_other_tags(self):
        others = [{"tag_name": "v0.29.0-beta.1", "prerelease": True}, {"tag_name": "world-server-test-3"}, {"tag_name": "sources"}]
        self.assertEqual(self.runtime.newest([*others, self.release]).tag, "v0.28.8")

    def test_a_checked_build_is_unpacked_into_its_one_folder(self):
        self.assertIsNone(self.runtime.current())
        self.assertEqual(self.runtime.install(self.archive), "v0.28.8")
        self.assertEqual((self.runtime.current(), self.runtime.versions()), ("v0.28.8", ["v0.28.8"]))
        self.assertFalse((self.runtime.root / "current").exists())
        self.assertEqual([path.name for path in self.runtime.root.glob(".unpack.*")], [])

    def test_a_changed_download_is_refused(self):
        self.release["assets"][0]["digest"] = "sha256:" + "0" * 64
        with self.assertRaisesRegex(builds.BuildError, "failed its check"):
            self.runtime.install(self.archive)
        self.assertFalse(self.runtime.present())

    def test_the_version_is_what_recompia_says_after_it_updated_itself(self):
        self.runtime.install(self.archive)
        (self.runtime.root / recompia.VERSION).write_text("0.29.1\n")
        self.assertEqual(self.runtime.current(), "v0.29.1")

    def test_putting_the_program_back_leaves_the_owners_files(self):
        self.runtime.install(self.archive)
        self.owned()
        self.runtime.program.unlink()
        self.runtime.install(self.archive)
        self.assertEqual((self.runtime.root / "save" / "slot").read_text(), "mine")
        self.assertEqual(self.runtime.current(), "v0.28.8")

    def test_a_release_never_replaces_the_owners_files(self):
        self.runtime.install(self.archive)
        self.owned()
        tree = self.tmp / "tree"
        (tree / "save").mkdir(parents=True)
        self.runtime.adopt(tree, builds.Build("v0.28.9"))
        self.assertEqual((self.runtime.root / "save" / "slot").read_text(), "mine")

    def test_removal_keeps_saves_and_settings_and_deletes_what_can_be_made_again(self):
        self.runtime.install(self.archive)
        self.owned()
        for name in ("build", "shader_cache", "mods"):
            (self.runtime.root / name).mkdir()
        self.runtime.remove()
        self.assertEqual(sorted(path.name for path in self.runtime.root.iterdir()), ["mods", "pkp.ini", "save"])
        self.assertFalse(self.runtime.present())

    def test_removal_leaves_no_empty_folder(self):
        self.runtime.install(self.archive)
        self.runtime.remove()
        self.assertFalse(self.runtime.root.exists())

    def test_it_is_not_installed_on_a_steam_frame(self):
        with _paths.on_device("steam-frame"), self.assertRaisesRegex(builds.BuildError, "only on x86-64 devices, not on this Steam Frame"):
            self.runtime.newest([self.release])


if __name__ == "__main__":
    unittest.main()
