import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

import _paths

FULL = "cp: error writing '{}': No space left on device"
EXCHANGES = "--exchange" in subprocess.run(["mv", "--help"], capture_output=True, text=True, check=False).stdout


class InstallScriptTests(unittest.TestCase):
    """``install.sh`` as ``curl | bash`` runs it, alone in a folder, with stand-ins for the programs it asks about the system."""

    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.program, self.downloads, self.stand_ins = (self.dir / name for name in ("program", "downloads", "stand-ins"))
        for folder in (self.downloads, self.stand_ins):
            folder.mkdir()
        self.answers("python3", "exit 0")
        self.answers("id", "echo 1000")
        archive = self.dir / "main.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for name in ("install.sh", "src/bin", "src/lib/nonsteamapps/__init__.py", "src/lib/nonsteamapps-cli", "src/share/config", "assets/artwork/youtube"):
                tar.add(_paths.ROOT / name, f"non-steam-apps-main/{name}")
        self.source = archive.as_uri()

    def answers(self, name, script):
        path = self.stand_ins / name
        path.write_text(f"#!/bin/bash\n{script}\n")
        path.chmod(0o755)

    def install(self, source=""):
        environ = {"HOME": str(self.dir / "home"), "PATH": f"{self.stand_ins}:{os.environ['PATH']}", "TMPDIR": str(self.downloads),
                   "NONSTEAMAPPS_HOME": str(self.program), "NONSTEAMAPPS_SOURCE_URL": source or self.source, "NONSTEAMAPPS_COPY_ONLY": "1"}
        with open(_paths.ROOT / "install.sh", "rb") as script:
            result = subprocess.run(["bash"], stdin=script, capture_output=True, text=True, env=environ, check=False)
        self.assertEqual(list(self.downloads.iterdir()), [])
        return result.returncode, result.stderr.splitlines()

    def test_the_program_is_downloaded_and_copied(self):
        status, lines = self.install()
        self.assertEqual((status, lines[0]), (0, f"==> Downloading NonSteamApps from {self.source}"), lines)
        self.assertEqual(sorted(path.name for path in self.program.iterdir()), ["artwork", "bin", "lib", "share"])
        self.assertTrue(os.access(self.program / "bin" / "nonsteamapps", os.X_OK))

    def test_root_and_an_older_python_are_refused_before_anything_is_downloaded(self):
        for name, answer, reason in (("id", "echo 0", "run the installer as your normal user"), ("python3", "exit 1", "Python 3.14 or newer is required")):
            with self.subTest(name):
                before = (self.stand_ins / name).read_text()
                self.answers(name, answer)
                status, lines = self.install()
                self.assertEqual((status, len(lines)), (1, 1), lines)
                self.assertTrue(lines[0].startswith(f"error: {reason}"), lines)
                self.assertFalse(self.program.exists())
                (self.stand_ins / name).write_text(before)

    def test_a_full_disk_leaves_the_program_as_it_was_and_says_so_in_one_line(self):
        self.assertEqual(self.install()[0], 0)
        kept = self.program / "lib" / "kept"
        kept.touch()
        self.answers("cp", "mkdir \"$3\"; [[ $3 != *artwork* ]] || { for _ in 1 2 3; do echo \"" + FULL.format("$3") + "\" >&2; done; exit 1; }")
        status, lines = self.install()
        self.assertEqual((status, lines[2:]), (1, [f"error: could not copy NonSteamApps to {self.program}, so it stays as it was: "
                                                   + FULL.format(self.program / ".artwork.new")]), lines)
        self.assertEqual(sorted(path.name for path in self.program.iterdir()), ["artwork", "bin", "lib", "share"])
        self.assertTrue(kept.exists())

    def test_an_older_mv_that_cannot_exchange_folders_replaces_them(self):
        self.assertEqual(self.install()[0], 0)
        old = self.program / "lib" / "old"
        old.touch()
        self.answers("mv", f'[[ $2 == --exchange ]] && exit 1; exec {shutil.which("mv")} "$@"')
        status, lines = self.install()
        self.assertEqual((status, len(lines)), (0, 2), lines)
        self.assertEqual(sorted(path.name for path in self.program.iterdir()), ["artwork", "bin", "lib", "share"])
        self.assertTrue((self.program / "lib" / "nonsteamapps-cli").is_file())
        self.assertFalse(old.exists())

    def test_a_stop_as_the_program_is_replaced_waits_until_it_is_there_whole(self):
        self.assertEqual(self.install()[0], 0)
        old = self.program / "lib" / "old"
        old.touch()
        self.answers("mv", f'kill -s HUP "$PPID"; kill -s INT "$PPID"; exec {shutil.which("mv")} "$@"')
        status, lines = self.install()
        self.assertEqual(status, 0, lines)
        self.assertEqual(sorted(path.name for path in self.program.iterdir()), ["artwork", "bin", "lib", "share"])
        self.assertFalse(old.exists())

    @unittest.skipUnless(EXCHANGES, "needs mv from coreutils 9.5 or newer")
    def test_each_folder_of_the_program_is_there_at_every_moment(self):
        self.assertEqual(self.install()[0], 0)
        seen = self.dir / "seen"
        self.answers("mv", f'{shutil.which("mv")} "$@" && cd "$NONSTEAMAPPS_HOME" && echo * >>{seen}')
        self.assertEqual(self.install()[0], 0)
        self.assertEqual(seen.read_text(), "artwork bin lib share\n" * 4)

    def test_a_download_that_fails_is_named(self):
        missing = (self.dir / "missing.tar.gz").as_uri()
        status, lines = self.install(missing)
        self.assertEqual((status, lines[-1]), (1, f"error: could not download NonSteamApps from {missing}"), lines)
