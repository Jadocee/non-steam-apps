import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import _paths
from nonsteamapps import onpath


class OnPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.launcher = self.tmp / "program" / "bin" / "nonsteamapps"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text("#!/bin/sh\n")
        self.record = self.tmp / "state" / "command.json"

    def test_each_is_added_once_and_stays_away_once_taken_away(self):
        self.assertEqual(onpath.add_once(self.launcher, self.home, self.record), ["link", "bashrc"])
        link = self.home / ".local/bin/nonsteamapps"
        self.assertEqual(os.readlink(link), str(self.launcher))
        self.assertEqual((self.home / ".bashrc").read_text(), onpath.BLOCK)
        self.assertEqual(onpath.add_once(self.launcher, self.home, self.record), [])
        link.unlink()
        (self.home / ".bashrc").write_text("")
        self.assertEqual(onpath.add_once(self.launcher, self.home, self.record), [])
        self.assertFalse(os.path.lexists(link))
        self.assertEqual((self.home / ".bashrc").read_text(), "")

    def test_the_block_puts_the_folder_on_path_only_where_it_is_missing(self):
        script = self.tmp / "path.sh"
        script.write_text(onpath.BLOCK + 'printf "%s" "$PATH"\n')
        for start, wanted in (("/usr/bin", f"{self.home}/.local/bin:/usr/bin"), (f"/usr/bin:{self.home}/.local/bin", f"/usr/bin:{self.home}/.local/bin")):
            with self.subTest(start=start):
                found = subprocess.run(["/bin/sh", str(script)], env={"HOME": str(self.home), "PATH": start}, stdout=subprocess.PIPE, text=True)
                self.assertEqual(found.stdout, wanted)

    def test_someone_elses_command_and_block_stay(self):
        link = self.home / ".local/bin/nonsteamapps"
        link.parent.mkdir(parents=True)
        link.write_text("#!/bin/sh\n")
        (self.home / ".bashrc").write_text(f"{onpath.BEGIN}\nPATH=$HOME/bin:$PATH\n")
        self.assertEqual(onpath.add_once(self.launcher, self.home, self.record), ["taken"])
        self.assertEqual(onpath.add_once(self.launcher, self.home, self.record), ["taken"])
        self.assertEqual(onpath.remove(self.launcher, self.home), [])
        self.assertTrue(link.is_file())
        self.assertEqual((self.home / ".bashrc").read_text(), f"{onpath.BEGIN}\nPATH=$HOME/bin:$PATH\n")

    def test_a_linked_bashrc_gets_the_block_in_the_file_it_links_to(self):
        dotfiles = self.tmp / "dotfiles"
        dotfiles.mkdir()
        (dotfiles / "bashrc").write_text("export EDITOR=vim")
        (self.home / ".bashrc").symlink_to(dotfiles / "bashrc")
        onpath.add_once(self.launcher, self.home, self.record)
        self.assertTrue((self.home / ".bashrc").is_symlink())
        self.assertEqual((dotfiles / "bashrc").read_text(), "export EDITOR=vim\n" + onpath.BLOCK)
        self.assertEqual(onpath.remove(self.launcher, self.home), ["link", "bashrc"])
        self.assertEqual((dotfiles / "bashrc").read_text(), "export EDITOR=vim\n")
        self.assertTrue((self.home / ".bashrc").is_symlink())
