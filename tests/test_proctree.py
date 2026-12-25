"""The device's processes, read from ``/proc``, with a stand-in for it where a test needs names of its own."""

import ctypes
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _paths  # noqa: F401
from nonsteamapps import proctree

CUT = "Pokémon Légendé".encode("utf-8")[:-1]


class ProcTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.proc = Path(self.tmp.name)

    def process(self, pid, name, parent=1, state="S", argv=b""):
        folder = self.proc / str(pid)
        folder.mkdir()
        (folder / "comm").write_bytes(name + b"\n")
        (folder / "stat").write_bytes(b"%d (%s) %s %d " % (pid, name, state.encode(), parent) + b" ".join(b"%d" % field for field in range(5, 53)))
        (folder / "cmdline").write_bytes(argv)

    def test_a_name_cut_inside_a_character_hides_no_process(self):
        self.assertRaises(UnicodeDecodeError, CUT.decode)
        self.process(20, CUT, parent=1)
        self.process(21, b"steam", parent=20)
        self.assertEqual(proctree.parents(self.proc), {20: 1, 21: 20})
        self.assertEqual(proctree.named("steam", self.proc), [21])
        self.assertEqual(proctree.program(20, self.proc), "Pokémon Légend\N{REPLACEMENT CHARACTER}")
        self.assertTrue(proctree.running(20, self.proc))

    def test_a_name_may_hold_brackets_and_spaces(self):
        self.process(20, b"a) S 7 (b", parent=9)
        self.assertEqual(proctree.parents(self.proc), {20: 9})
        self.assertEqual(proctree.started(20, self.proc), "22")

    def test_a_process_is_as_old_as_the_time_since_it_started(self):
        self.process(20, b"steam")
        ticks = os.sysconf("SC_CLK_TCK")
        (self.proc / "uptime").write_text(f"{22 / ticks + 90:.2f} 400.00\n")
        self.assertAlmostEqual(proctree.age(20, self.proc), 90.0, places=2)
        self.assertEqual(proctree.age(99, self.proc), 0.0)
        (self.proc / "uptime").unlink()
        self.assertEqual(proctree.age(20, self.proc), 0.0)

    def test_a_process_runs_in_the_innermost_unit(self):
        for cgroup, unit in (("0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-steam@autostart.service\n", "app-steam@autostart.service"),
                             ("0::/user.slice/user-1000.slice/user@1000.service/session.slice/steam.service/child\n", "steam.service"),
                             ("0::/user.slice/user-1000.slice/session-3.scope\n", "session-3.scope"), ("0::/\n", "")):
            with self.subTest(cgroup):
                (self.proc / "20").mkdir(exist_ok=True)
                (self.proc / "20" / "cgroup").write_text(cgroup)
                self.assertEqual(proctree.unit(20, self.proc), unit)
        self.assertEqual(proctree.unit(99, self.proc), "")

    def test_only_this_users_processes_are_named(self):
        self.process(12, b"konsole")
        (self.proc / "self").mkdir()
        (self.proc / "self" / "comm").write_text("plasmashell\n")
        self.assertEqual(proctree.named("plasmashell", self.proc), [])
        self.process(34, b"plasmashell")
        self.assertEqual(proctree.named("plasmashell", self.proc), [34])
        with mock.patch("nonsteamapps.proctree.os.getuid", return_value=os.getuid() + 1):
            self.assertEqual(proctree.named("plasmashell", self.proc), [])
        self.assertEqual(proctree.named("plasmashell", self.proc / "missing"), [])

    def test_a_program_is_known_by_the_name_it_was_started_with(self):
        self.process(20, b"electron", argv=b"/app/bin/element-desktop\0--profile=x\0")
        self.assertEqual(proctree.command_line(20, self.proc), ["/app/bin/element-desktop", "--profile=x"])
        self.assertEqual(proctree.program(20, self.proc), "element-desktop")
        self.assertEqual((proctree.command_line(99, self.proc), proctree.program(99, self.proc)), ([], ""))

    def test_a_process_that_has_exited_but_was_not_waited_for_has_ended(self):
        for pid, state in ((20, "Z"), (21, "X")):
            self.process(pid, b"steam", state=state)
            self.assertFalse(proctree.running(pid, self.proc))
            self.assertIsNone(proctree.started(pid, self.proc))


class RealProcTests(unittest.TestCase):
    def test_a_process_runs_until_it_has_ended(self):
        child = subprocess.Popen(["sleep", "30"])
        begun = proctree.started(child.pid)
        self.assertTrue(begun and begun.isdigit())
        self.assertEqual(proctree.started(child.pid), begun)
        self.assertTrue(proctree.running(child.pid))
        self.assertEqual(proctree.parents()[child.pid], os.getpid())
        child.kill()
        while proctree.running(child.pid):
            time.sleep(0.01)
        self.assertIsNone(proctree.started(child.pid))
        child.wait()
        self.assertFalse(proctree.running(child.pid))
        self.assertIsNotNone(proctree.started(os.getpid()))

    def test_a_program_that_names_itself_badly_is_read_through_the_real_proc(self):
        prctl = getattr(ctypes.CDLL(None), "prctl", None)
        if prctl is None:
            self.skipTest("needs Linux's prctl")
        reader, writer = os.pipe()
        pid = os.fork()
        if not pid:
            os.close(writer)
            prctl(15, CUT, 0, 0, 0)
            os.read(reader, 1)
            os._exit(0)
        os.close(reader)
        try:
            self.assertIn(pid, proctree.parents())
            self.assertTrue(proctree.running(pid))
        finally:
            os.close(writer)
            os.waitpid(pid, 0)


if __name__ == "__main__":
    unittest.main()
